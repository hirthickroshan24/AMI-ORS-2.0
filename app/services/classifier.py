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
    def is_manager_escalation_request(message: str) -> bool:
        text = message.casefold().replace("\u2019", "'")
        if re.search(
            r"\b(?:don't|do not|never|not)\s+(?:want|need|request|wish|ask|escalate)\b",
            text,
        ):
            return False
        return bool(re.search(
            r"\b(?:speak|talk)\s+(?:to|with)\s+(?:a|the|your)\s+(?:manager|supervisor)\b|"
            r"\b(?:want|need|request)\s+(?:a|the|your)\s+(?:manager|supervisor)\b|"
            r"\bescalat(?:e|ing)\s+(?:(?:this|it|my\s+(?:case|issue|ticket|request|complaint))\s+)?(?:to\s+)?(?:a|the|your)\s+(?:manager|supervisor|human)\b",
            text,
        ))

    @staticmethod
    def is_clearly_vague_help_request(message: str) -> bool:
        """True for unambiguous help-seeking phrases that warrant a local clarification response."""
        text = message.casefold().replace("\u2019", "'").strip()
        cleaned = re.sub(r"[!.,?]+$", "", text).strip()
        cleaned = re.sub(r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening))[\s,!.]*", "", cleaned).strip()
        if not cleaned:
            return False
        return bool(re.fullmatch(
            r"(?:i\s+)?(?:really\s+)?(?:need|want)\s+(?:some\s+)?(?:help|assistance|support)|"
            r"(?:can|could|would)\s+you\s+(?:please\s+)?help(?:\s+me)?|"
            r"(?:please\s+)?help\s+me(?:\s+please)?|"
            r"i\s+have\s+(?:a|an)\s+(?:problem|issue|question)",
            cleaned,
        ))

    @staticmethod
    def is_purely_informational_question(message: str) -> bool:
        """True only for standalone FAQ/policy/how-to questions with no actionable issue or complaint."""
        text = message.casefold().replace("\u2019", "'").strip()
        if not text:
            return False
        # Exclude any actionable issue, dispute, claim, or escalation phrase anywhere in the message.
        if EnquiryClassifier.is_manager_escalation_request(message):
            return False
        if re.search(
            r"\b(?:charged\s+(?:twice|double)|(?:double|duplicate)\s+charg(?:e|es)|"
            r"cannot\s+(?:log\s*in|sign\s*in|access)|can't\s+(?:log\s*in|sign\s*in|access)|unable\s+to\s+(?:log\s*in|sign\s*in|access)|"
            r"arrived\s+damaged|damaged\s+product|broken|crashing|not\s+working|keeps\s+failing|"
            r"want\s+(?:a\s+|to\s+)?(?:refund|make\s+a\s+warranty\s+claim|submit\s+a\s+claim)|"
            r"need\s+(?:a\s+)?refund|request\s+(?:a\s+)?refund|refund\s+me|help\s+(?:me\s+)?with\s+(?:a\s+|my\s+)?refund|"
            r"make\s+a\s+(?:warranty\s+)?claim|file\s+a\s+claim|submit\s+a\s+claim|"
            r"create\s+(?:a\s+)?ticket|unresolved|contacted\s+support|reported\s+this|"
            r"complaint|unacceptable|terrible|angry|sue|lawsuit|legal|cancel\s+my|please\s+cancel)\b",
            text,
        ):
            return False
        # Require a single standalone informational question pattern.
        cleaned = re.sub(r"[!.,?]+$", "", text).strip()
        return bool(re.fullmatch(
            r"(?:what\s+(?:is|are)|what's|how\s+(?:do|does|can|long)|"
            r"(?:can|could)\s+you\s+(?:please\s+)?explain|"
            r"tell\s+me\s+about|"
            r"(?:do|does|can)\s+(?:you|i|the|your))\b[^?]*",
            cleaned,
        )) and "?" not in text[:-1]

    @staticmethod
    def is_ambiguous_request(message: str) -> bool:
        text = message.casefold().replace("\u2019", "'").strip()
        cleaned = re.sub(r"[!.,?]+$", "", text).strip()
        cleaned = re.sub(r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening))[\s,!.]*", "", cleaned).strip()
        if not cleaned:
            return False
        return bool(re.fullmatch(
            r"(?:i\s+)?(?:really\s+)?(?:need|want)\s+(?:some\s+)?(?:help|assistance|support)|"
            r"(?:can|could|would)\s+you\s+(?:please\s+)?help(?:\s+me)?|"
            r"help(?:\s+me)?(?:\s+please)?|"
            r"(?:please\s+)?(?:help|assist)(?:\s+me)?|"
            r"i\s+have\s+(?:a|an)\s+(?:problem|issue|question)|"
            r"something\s+is\s+(?:wrong|broken|not\s+working)|"
            r"it(?:'s|\s+is)\s+(?:not\s+working|broken)",
            cleaned,
        ))

    @staticmethod
    def complaint_priority_for_message(message: str) -> PriorityEnum:
        text = message.casefold().replace("\u2019", "'")
        if re.search(
            r"\b(?:sue|legal|lawsuit|attorney|lawyer|immediately|fraud|stolen|security\s+breach|unauthorized\s+access)\b",
            text,
        ):
            return PriorityEnum.URGENT
        return PriorityEnum.HIGH

    @staticmethod
    def detect_billing_intent(text: str) -> bool:
        return bool(re.search(
            r"\b(?:charged\s+(?:twice|double)|(?:double|duplicate)\s+charg(?:e|es)|"
            r"(?:incorrect|wrong)\s+(?:invoice|charge|payment)|"
            r"(?:invoice|charge|payment)\s+(?:is|was|looks)\s+(?:incorrect|wrong)|"
            r"(?:billing|payment|invoice)\s+(?:issue|error|dispute)|"
            r"(?:check|review|verify)\s+(?:my|our|the)\s+(?:invoice|charge|payment)|"
            r"(?:request|want|need|help\s+(?:me\s+)?with|ask(?:ing)?\s+about)\s+(?:a\s+|my\s+|the\s+)?refund|"
            r"refund\s+(?:request|policy|review|status)|"
            r"refund)\b",
            text,
        ))

    @staticmethod
    def detect_support_intent(text: str) -> bool:
        return bool(re.search(
            r"\b(?:cannot|can't|unable to)\s+(?:log\s*(?:in|into)|sign\s*in|access)\b|"
            r"\b(?:dashboard|application|app|system|website|service|account)\s+(?:is|runs|has been|keeps)\s+"
            r"(?:very\s+|extremely\s+)?(?:slow|failing|broken|not working|crashing|down|freezing)\b|"
            r"\b(?:forgot|reset|locked out of)\b.{0,25}\b(?:password|account)\b|"
            r"\b(?:help|troubleshoot|fix)\b.{0,30}\b(?:login|log in|dashboard|technical issue|account)\b|"
            r"\btechnical\s+(?:issue|problem|error)\b",
            text,
        ))

    @staticmethod
    def detect_secondary_intent_for_complaint(message: str):
        text = message.casefold().replace("\u2019", "'")
        if EnquiryClassifier.detect_billing_intent(text):
            return CategoryEnum.BILLING
        if EnquiryClassifier.detect_support_intent(text):
            return CategoryEnum.SUPPORT
        return None

    def local_fallback_plan(self, message: str):
        """Return a conservative policy classification and whether it is informational.

        A missing plan requires clarification before any ticket action.
        """
        text = message.casefold().replace("’", "'")
        if self.is_ambiguous_request(message):
            return None
        if re.search(r"\b(?:if|hypothetically|example|suppose)\b|"
                     r"\b(?:not|no|never|didn't|wasn't|weren't)\s+(?:(?:been|a|any)\s+)?"
                     r"(?:charged|charge|duplicate|double|incorrect|wrong|slow|unacceptable)\b|"
                     r"\b(?:don't|do not|never|wasn't|weren't|isn't|is not)\s+"
                     r"(?:want|need|ask|request|charged|slow|failing|complain|escalate)\b", text):
            return None
        complaint = self.is_manager_escalation_request(message) or bool(re.search(
            r"\b(?:unacceptable|terrible|unhappy|disappointed|ignored|angry|worst|frustrated)\b|"
            r"\b(?:service|support|account|app|system)\s+(?:keeps|continues to)\s+(?:fail(?:ing)?|crash(?:ing)?)\b|"
            r"\b(?:nobody|no\s+one)\s+has\s+(?:helped|resolved|replied|responded|fixed)\b|"
            r"\b(?:unresolved|still\s+not\s+resolved)\b|"
            r"\b(?:contacted|reported|reached\s+out)\b.{0,30}\b(?:multiple|several|two|three|\d+)\s+times\b",
            text,
        ))
        support = self.detect_support_intent(text)
        billing = self.detect_billing_intent(text)
        sales = bool(re.search(r"\b(?:pricing|prices?|product features|sales|demo|quote)\b|"
                               r"\b(?:show|compare|available|what|which)\b.{0,25}\bplans?\b", text))
        if (complaint or support or billing) and not re.search(
            r"\b(?:show|compare|tell|ask|request|want|need|contact)\b.{0,30}\b(?:pricing|prices?|plans?|sales|demo|quote)\b", text
        ):
            sales = False
        categories = [cat for cat, found in ((CategoryEnum.COMPLAINT, complaint),
                      (CategoryEnum.SUPPORT, support), (CategoryEnum.BILLING, billing),
                      (CategoryEnum.SALES, sales)) if found]
        question = bool(re.search(r"^(?:what (?:is|are)|what's|how (?:do|does|can)|"
                                  r"(?:can you )?explain|tell me about|does (?:the|your)|"
                                  r"is there|are there|can i)\b", text))
        if not categories:
            # General informational KB questions (e.g. product warranty/policy) can be
            # answered locally ONLY if sufficient KB evidence exists; no ticket is created.
            if question and not re.search(r"\b(?:my|our)\s+(?:account|order|bill|invoice|ticket)\b", text):
                return ClassificationResult(
                    category=CategoryEnum.OTHER,
                    secondary_category=None,
                    confidence=0.8,
                    summary=message.strip()[:80],
                    reasoning="Local informational question lookup (no ticket created)",
                    sentiment=SentimentEnum.NEUTRAL,
                    priority=PriorityEnum.LOW,
                    human_escalation_required=False,
                ), True
            return None
        if len(categories) > 2:
            return None
        base = self.heuristic_classify(message)
        if not complaint and support and billing:
            ordered = [CategoryEnum.SUPPORT, CategoryEnum.BILLING]
        else:
            ordered = sorted(categories, key=lambda c: (CategoryEnum.COMPLAINT, CategoryEnum.BILLING,
                                                       CategoryEnum.SALES, CategoryEnum.SUPPORT).index(c))
        primary = ordered[0]
        secondary = ordered[1].value if len(ordered) > 1 else None
        informational = len(ordered) == 1 and not complaint and (
            (primary == CategoryEnum.SALES and not re.search(r"\b(?:demo|quote|purchase|buy|upgrade)\b", text))
            or question)
        billing_dispute = billing and bool(re.search(r"\b(?:charged|double|duplicate|incorrect|wrong|dispute|refund|error)\b", text))
        priority = (self.complaint_priority_for_message(message) if primary == CategoryEnum.COMPLAINT else
                    PriorityEnum.HIGH if billing_dispute else PriorityEnum.LOW if informational else PriorityEnum.MEDIUM)
        return base.model_copy(update={
            "category": primary, "secondary_category": secondary, "priority": priority,
            "sentiment": SentimentEnum.NEGATIVE if complaint else SentimentEnum.NEUTRAL,
            "human_escalation_required": complaint or billing_dispute,
            "reasoning": "Local policy matched " + " + ".join(c.value for c in ordered),
            "summary": message.strip()[:80],
        }), informational

    @staticmethod
    def heuristic_classify(message: str) -> ClassificationResult:
        p_lower = message.lower()
        secondary = None

        is_complaint = (
            EnquiryClassifier.is_manager_escalation_request(message)
            or EnquiryClassifier._matches_any(
                p_lower,
                [
                    "complaint", "angry", "terrible", "worst", "unacceptable",
                    "sue", "legal", "lawsuit", "damaged", "disappointed", "unhappy",
                    "manager", "failing all", "ignored", "unresolved", "nobody has helped",
                    "no one has helped", "multiple times", "repeatedly",
                ],
            )
            or bool(re.search(r"\bkeeps?\s+(?:failing|crashing)\b", p_lower))
        )
        is_billing = EnquiryClassifier.detect_billing_intent(p_lower) or EnquiryClassifier._matches_any(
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
        is_support = EnquiryClassifier.detect_support_intent(p_lower) or EnquiryClassifier._matches_any(
            p_lower,
            [
                "help", "bug", "error", "broken", "support",
                "not working", "login", "log in", "log into", "sign in", "signin",
                "password", "forgot", "reset", "locked", "unlock", "2fa", "mfa",
                "timeout", "fix", "port", "crashing", "crash",
            ],
        )

        # Precedence: Complaint > Support+Billing (factual dual issue) / Billing > Sales > Support > Other
        if is_complaint:
            cat = CategoryEnum.COMPLAINT
            prio = EnquiryClassifier.complaint_priority_for_message(message)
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
