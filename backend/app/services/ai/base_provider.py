import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class InferenceResult:
    """Result of AI journal inference."""
    account_code: str
    account_name: str
    debit_credit: str
    amount: float
    tax_rate: float
    tax_type: str
    confidence: float
    reasoning: str


def inference_result_from_line(line: Any, *, source: str) -> InferenceResult | None:
    """Convert one LLM journal line to InferenceResult, rejecting broken numbers.

    LLM responses are untrusted input. A line whose amount, tax_rate, or
    confidence is missing, unconvertible, or non-finite is skipped rather than
    being silently coerced to zero or allowed to propagate as inf/nan.
    """
    if not isinstance(line, dict):
        logger.warning(
            "Skipping malformed inference line from %s: expected object, got %s",
            source,
            type(line).__name__,
        )
        return None

    numeric_values: dict[str, float] = {}
    for field in ("amount", "tax_rate", "confidence"):
        if field not in line:
            logger.warning(
                "Skipping malformed inference line from %s: missing numeric field %s",
                source,
                field,
            )
            return None
        raw_value = line[field]
        try:
            value = float(raw_value)
        except (TypeError, ValueError, OverflowError):
            logger.warning(
                "Skipping malformed inference line from %s: %s is not numeric (%r)",
                source,
                field,
                raw_value,
            )
            return None
        if not math.isfinite(value):
            logger.warning(
                "Skipping malformed inference line from %s: %s is non-finite (%r)",
                source,
                field,
                raw_value,
            )
            return None
        numeric_values[field] = value

    return InferenceResult(
        account_code=line.get("account_code", ""),
        account_name=line.get("account_name", ""),
        debit_credit=line.get("debit_credit", "debit"),
        amount=numeric_values["amount"],
        tax_rate=numeric_values["tax_rate"],
        tax_type=line.get("tax_type", "non_taxable"),
        confidence=numeric_values["confidence"],
        reasoning=line.get("reasoning", ""),
    )


@dataclass
class InferenceRequest:
    """Input for AI journal inference."""
    description: str
    amount: float
    transaction_date: str
    partner_name: str | None = None
    document_text: str | None = None
    company_context: dict | None = None


class AIProvider(ABC):
    """Abstract base class for AI providers (OpenAI, Anthropic)."""

    @abstractmethod
    async def infer_journal(self, request: InferenceRequest) -> list[InferenceResult]:
        """Infer journal lines from natural language description."""
        pass

    @abstractmethod
    async def predict_tax(self, description: str, amount: float) -> dict:
        """Predict tax category and rate for a transaction."""
        pass

    @abstractmethod
    async def detect_anomaly(self, journal_data: dict) -> dict:
        """Detect anomalies in journal data."""
        pass

    async def extract_document_fields(
        self, text: str, image_base64: str | None = None
    ) -> dict:
        """Extract structured fields from a document (date/amount/counterparty).

        Vision-capable providers override this to read the document image
        directly. Returns a dict with keys: transaction_date (ISO string),
        amount (number), counterparty_name (str), confidence (0.0-1.0).
        """
        raise NotImplementedError("This provider does not support document extraction")
