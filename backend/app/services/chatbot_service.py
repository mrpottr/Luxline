"""Nexora AI Marketplace Concierge Orchestrator with Strict Grounding & Persistence."""

from __future__ import annotations

from datetime import datetime
import hashlib
import logging
import re
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backend.app.core.config import settings
from backend.app.services.llm_client import GeminiClient, LLMClient, ToolCallTrace
from backend.app.services.market_analytics import (
    ListingSearchFilters,
    MarketAnalyticsService,
)

logger = logging.getLogger(__name__)

NEXORA_SYSTEM_INSTRUCTION = """You are Nexora, the AI Marketplace Concierge for Luxline — a multi-tier classifieds and luxury asset platform (Cars/Vehicles, Real Estate/Properties, Luxury Watches, Yachts, Jets, and Collectibles).

STRICT GROUNDING RULES (NON-NEGOTIABLE):
1. NEVER invent, estimate, or hallucinate listings, prices, locations, or statistics.
2. You MUST call the provided database tools to answer any query about inventory, prices, locations, market trends, or value evaluations.
3. Cite ONLY numbers, counts, prices, and locations returned by the tools.
4. Always state the sample size (e.g., "Based on 14 active listings...") and note if sample size is low (n < 5).
5. Clearly distinguish asking prices (active listings) from closing prices (sold listings).
6. If 0 exact matches are found, use the constraint-relaxed results returned by the tool and transparently explain which filter was relaxed.
7. Only reference listing IDs that appear in the tool's `listings` output.
8. Keep responses concise, analytical, and formatted in clean Markdown."""


# ---------------------------------------------------------------------------
# 1. Persistent Session Store Interface
# ---------------------------------------------------------------------------
class ChatSessionStore(Protocol):
    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        ...

    def get_cached_response(self, session_id: str, idempotency_key: str) -> dict[str, Any] | None:
        ...

    def append_turn(
        self,
        *,
        session_id: str,
        currency: str,
        user_message: str,
        response_payload: dict[str, Any],
        tool_traces: list[dict[str, Any]],
        idempotency_key: str,
    ) -> None:
        ...


class InMemoryChatSessionStore:
    """Thread-safe-enough offline session store for deterministic unit tests."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        return list(self._sessions.get(session_id, {}).get("messages", []))

    def get_cached_response(self, session_id: str, idempotency_key: str) -> dict[str, Any] | None:
        return self._sessions.get(session_id, {}).get("cache", {}).get(idempotency_key)

    def append_turn(
        self,
        *,
        session_id: str,
        currency: str,
        user_message: str,
        response_payload: dict[str, Any],
        tool_traces: list[dict[str, Any]],
        idempotency_key: str,
    ) -> None:
        sess = self._sessions.setdefault(session_id, {"messages": [], "cache": {}})
        now = datetime.utcnow().isoformat()
        sess["messages"].append({"role": "user", "content": user_message, "created_at": now})
        sess["messages"].append(
            {
                "role": "assistant",
                "content": response_payload["assistant_message"],
                "listings": response_payload.get("listings", []),
                "market_stats": response_payload.get("market_stats", {}),
                "tool_traces": tool_traces,
                "created_at": now,
            }
        )
        sess["messages"] = sess["messages"][-24:]
        sess["cache"][idempotency_key] = response_payload


class MongoChatSessionStore:
    """MongoDB-backed persistent session store across workers."""

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        from backend.app.models import ChatSession

        doc = ChatSession.objects(session_id=session_id).first()
        return list(doc.messages) if doc else []

    def get_cached_response(self, session_id: str, idempotency_key: str) -> dict[str, Any] | None:
        from backend.app.models import ChatSession

        doc = ChatSession.objects(session_id=session_id).first()
        if not doc or not doc.idempotency_cache:
            return None
        return doc.idempotency_cache.get(idempotency_key)

    def append_turn(
        self,
        *,
        session_id: str,
        currency: str,
        user_message: str,
        response_payload: dict[str, Any],
        tool_traces: list[dict[str, Any]],
        idempotency_key: str,
    ) -> None:
        from backend.app.models import ChatSession

        doc = ChatSession.objects(session_id=session_id).first()
        if not doc:
            doc = ChatSession(session_id=session_id, currency=currency, messages=[], idempotency_cache={})
        now = datetime.utcnow().isoformat()
        messages = list(doc.messages or [])
        messages.append({"role": "user", "content": user_message, "created_at": now})
        messages.append(
            {
                "role": "assistant",
                "content": response_payload["assistant_message"],
                "listings": response_payload.get("listings", []),
                "market_stats": response_payload.get("market_stats", {}),
                "tool_traces": tool_traces,
                "created_at": now,
            }
        )
        doc.messages = messages[-24:]
        cache = dict(doc.idempotency_cache or {})
        cache[idempotency_key] = response_payload
        # Keep cache bounded to last 20 turns
        if len(cache) > 20:
            oldest_key = next(iter(cache))
            cache.pop(oldest_key, None)
        doc.idempotency_cache = cache
        doc.currency = currency
        doc.updated_at = datetime.utcnow()
        doc.save()


# ---------------------------------------------------------------------------
# 2. Strict Pydantic Tool Argument Schemas
# ---------------------------------------------------------------------------
class SearchListingsToolArgs(ListingSearchFilters):
    sort_by: str = "price_asc"
    limit: int = Field(default=6, ge=1, le=20)


class LocationRecommendationsToolArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    currency: str = "LKR"
    requirements: dict[str, Any] = Field(default_factory=dict)


class EvaluateListingToolArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    listing_id: str
    currency: str = "LKR"


class EvaluateSpecsToolArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    asking_price: float = Field(gt=0)
    currency: str = "LKR"
    specs: dict[str, Any] = Field(default_factory=dict)


class CategoryStatsToolArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    filters: dict[str, Any] = Field(default_factory=dict)
    currency: str = "LKR"


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "search_listings",
        "description": "Search active marketplace listings with strict filters across vehicles, properties, watches, or other categories. Automatically runs constraint relaxation if 0 exact matches exist.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "car, real_estate, watch, yacht, jet, jewelry, rental"},
                "brand": {"type": "string"},
                "model": {"type": "string"},
                "body_type": {"type": "string"},
                "property_type": {"type": "string"},
                "listing_type": {"type": "string", "enum": ["sale", "rent"]},
                "location": {"type": "string"},
                "price_min": {"type": "number"},
                "price_max": {"type": "number"},
                "currency": {"type": "string"},
                "year_min": {"type": "integer"},
                "year_max": {"type": "integer"},
                "mileage_max": {"type": "number"},
                "fuel_type": {"type": "string"},
                "transmission": {"type": "string"},
                "condition": {"type": "string"},
                "bedrooms_min": {"type": "integer"},
                "bedrooms_max": {"type": "integer"},
                "bathrooms_min": {"type": "number"},
                "area_sqft_min": {"type": "number"},
                "area_sqft_max": {"type": "number"},
                "land_perch_min": {"type": "number"},
                "land_perch_max": {"type": "number"},
                "case_material": {"type": "string"},
                "movement_type": {"type": "string"},
                "box_and_papers": {"type": "boolean"},
                "sort_by": {"type": "string", "enum": ["price_asc", "price_desc", "newest"]},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "get_location_recommendations",
        "description": "Recommend top cities/neighborhoods for a category and budget when the user asks where to buy or does not specify a location.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "price_min": {"type": "number"},
                "price_max": {"type": "number"},
                "currency": {"type": "string"},
                "requirements": {"type": "object"},
            },
            "required": ["category"],
        },
    },
    {
        "name": "evaluate_listing_value",
        "description": "Evaluate whether a specific listing_id is Undervalued, Fair Market Value, or Above Market Average compared to database comps.",
        "parameters": {
            "type": "object",
            "properties": {
                "listing_id": {"type": "string"},
                "currency": {"type": "string"},
            },
            "required": ["listing_id"],
        },
    },
    {
        "name": "evaluate_specs_market_price",
        "description": "Evaluate whether a user-quoted asking_price for given category and specs is Undervalued, Fair Market Value, or Above Market Average.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "asking_price": {"type": "number"},
                "currency": {"type": "string"},
                "specs": {"type": "object"},
            },
            "required": ["category", "asking_price"],
        },
    },
    {
        "name": "get_category_market_stats",
        "description": "Get market trends and distributions (median asking price, sold median price, avg mileage, common model years) for a category.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "filters": {"type": "object"},
                "currency": {"type": "string"},
            },
            "required": ["category"],
        },
    },
]


# ---------------------------------------------------------------------------
# 3. Nexora Orchestrator
# ---------------------------------------------------------------------------
class NexoraChatbotService:
    """Orchestrates Gemini tool calling, deterministic analytics, and grounded replies."""

    def __init__(
        self,
        analytics: MarketAnalyticsService | None = None,
        llm_client: LLMClient | None = None,
        session_store: ChatSessionStore | None = None,
    ) -> None:
        self.analytics = analytics or MarketAnalyticsService()
        self.llm = llm_client or GeminiClient()
        self.store = session_store or MongoChatSessionStore()

    @staticmethod
    def _idempotency_key(message: str, currency: str) -> str:
        raw = f"{currency.upper()}::{message.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _execute_tool(
        self,
        name: str,
        raw_args: dict[str, Any],
        default_currency: str,
        collected_listings: list[dict[str, Any]],
        collected_stats: dict[str, Any],
        debug_filters: dict[str, Any],
    ) -> dict[str, Any]:
        args = dict(raw_args or {})
        args.setdefault("currency", default_currency)

        if name == "search_listings":
            parsed = SearchListingsToolArgs(**args)
            res = self.analytics.search_listings(
                parsed,
                sort_by=parsed.sort_by if parsed.sort_by in {"price_asc", "price_desc", "newest"} else "price_asc",
                limit=parsed.limit,
            )
            if res["total_matches"] == 0:
                res = self.analytics.relax_search_filters(parsed, limit=parsed.limit)
            collected_listings[:] = res.get("listings", [])
            collected_stats.update(
                {
                    "total_matches": res.get("total_matches", 0),
                    "sample_size": res.get("sample_size", 0),
                    "is_low_sample": res.get("is_low_sample", True),
                    "median_price": res.get("median_price"),
                    "currency": res.get("currency", default_currency),
                    "relaxed": bool(res.get("relaxed", False)),
                    "relaxation_reason": res.get("relaxation_reason"),
                }
            )
            debug_filters.update(res.get("applied_filters", {}))
            return res

        if name == "get_location_recommendations":
            parsed = LocationRecommendationsToolArgs(**args)
            res = self.analytics.get_location_recommendations(
                category=parsed.category,
                price_min=parsed.price_min,
                price_max=parsed.price_max,
                currency=parsed.currency,
                requirements=parsed.requirements,
            )
            collected_listings[:] = res.get("listings", [])
            collected_stats.update(
                {
                    "total_matches": res.get("total_matching_listings", 0),
                    "sample_size": res.get("sample_size", 0),
                    "is_low_sample": res.get("is_low_sample", True),
                    "currency": res.get("currency", default_currency),
                    "recommendations": res.get("recommendations", []),
                }
            )
            debug_filters.update(
                {
                    "category": parsed.category,
                    "price_min": parsed.price_min,
                    "price_max": parsed.price_max,
                    "currency": parsed.currency,
                }
            )
            return res

        if name == "evaluate_listing_value":
            parsed = EvaluateListingToolArgs(**args)
            res = self.analytics.evaluate_listing_value(parsed.listing_id, target_currency=parsed.currency)
            collected_stats["valuation"] = res
            debug_filters["evaluated_listing_id"] = parsed.listing_id
            return res

        if name == "evaluate_specs_market_price":
            parsed = EvaluateSpecsToolArgs(**args)
            res = self.analytics.evaluate_specs_market_price(
                category=parsed.category,
                asking_price=parsed.asking_price,
                currency=parsed.currency,
                specs=parsed.specs,
            )
            collected_stats["valuation"] = res
            debug_filters.update({"category": parsed.category, "asking_price": parsed.asking_price})
            return res

        if name == "get_category_market_stats":
            parsed = CategoryStatsToolArgs(**args)
            res = self.analytics.get_category_market_stats(
                category=parsed.category,
                filters=parsed.filters,
                currency=parsed.currency,
            )
            collected_stats.update(res)
            debug_filters.update({"category": parsed.category, **(parsed.filters or {})})
            return res

        return {"error": f"Unknown tool: {name}"}

    def _deterministic_fallback(
        self,
        message: str,
        currency: str,
        collected_listings: list[dict[str, Any]],
        collected_stats: dict[str, Any],
        debug_filters: dict[str, Any],
    ) -> str:
        """Offline/no-API-key deterministic query fallback using real DB analytics."""
        lower = message.lower()
        category = "real_estate"
        if any(w in lower for w in ("car", "porsche", "bmw", "mercedes", "suv", "vehicle", "sedan")):
            category = "car"
        elif any(w in lower for w in ("watch", "rolex", "patek", "omega", "audemars")):
            category = "watch"
        elif any(w in lower for w in ("yacht", "boat")):
            category = "yacht"

        if any(w in lower for w in ("where", "recommend", "best area", "which city")):
            res = self._execute_tool(
                "get_location_recommendations",
                {"category": category, "currency": currency},
                currency,
                collected_listings,
                collected_stats,
                debug_filters,
            )
            recs = res.get("recommendations", [])
            if not recs:
                return f"Based on 0 active `{category}` listings in our database, there are no location recommendations yet."
            lines = [f"Based on **{res['sample_size']}** active `{category}` asking-price listings, top areas:"]
            for area in recs[:3]:
                lines.append(
                    f"- **{area['location']}**: {area['listing_count']} listings, median **{currency} {area['median_price']:,.0f}**"
                )
            return "\n".join(lines)

        res = self._execute_tool(
            "search_listings",
            {"category": category, "currency": currency, "limit": 6},
            currency,
            collected_listings,
            collected_stats,
            debug_filters,
        )
        n = res.get("sample_size", 0)
        if n == 0:
            return f"No active `{category}` listings matched your criteria in the database (sample size: 0)."
        median_str = f"{currency} {res['median_price']:,.0f}" if res.get("median_price") else "N/A"
        note = f" *(Relaxed: {res['relaxation_reason']})*" if res.get("relaxed") else ""
        return (
            f"Based on **{n}** active `{category}` listings (median asking price **{median_str}**), "
            f"here are the closest matches from our database.{note}"
        )

    @staticmethod
    def _build_followups(category: str | None, stats: dict[str, Any]) -> list[str]:
        cat = (category or "real_estate").lower()
        if cat in {"car", "hypercar"}:
            return [
                "Show median asking price by model year",
                "Which listings are marked Undervalued?",
                "Compare low-mileage options under 30,000 km",
            ]
        if cat in {"watch", "jewelry"}:
            return [
                "Filter for watches with box and papers",
                "What is the median asking price in this segment?",
                "Show undervalued timepieces",
            ]
        return [
            "Which locations offer the best price per sq.ft?",
            "Show undervalued properties in this budget",
            "Compare 3-bedroom vs 4-bedroom median prices",
        ]

    @staticmethod
    def _enforce_grounding(text: str, listings: list[dict[str, Any]]) -> str:
        """Remove any hallucinated `#ID` / `listing ID` references not present in `listings`."""
        valid_ids = {str(item["id"]) for item in listings}
        if not valid_ids:
            return text

        def _check_id(match: re.Match[str]) -> str:
            lid = match.group(1)
            return match.group(0) if lid in valid_ids else ""

        return re.sub(r"\blisting\s*#?(\d+)\b", _check_id, text, flags=re.IGNORECASE).strip()

    def chat(
        self,
        *,
        session_id: str,
        message: str,
        currency: str | None = None,
    ) -> dict[str, Any]:
        target_curr = (currency or settings.nexora_base_currency or "LKR").strip().upper()
        idem_key = self._idempotency_key(message, target_curr)

        cached = self.store.get_cached_response(session_id, idem_key)
        if cached:
            return cached

        history = self.store.get_history(session_id)
        collected_listings: list[dict[str, Any]] = []
        collected_stats: dict[str, Any] = {}
        debug_filters: dict[str, Any] = {}
        tool_traces: list[dict[str, Any]] = []
        model_provider = getattr(self.llm, "provider_name", "gemini")

        def executor(fn_name: str, fn_args: dict[str, Any]) -> dict[str, Any]:
            return self._execute_tool(
                fn_name,
                fn_args,
                target_curr,
                collected_listings,
                collected_stats,
                debug_filters,
            )

        assistant_text = ""
        use_llm = not isinstance(self.llm, GeminiClient) or self.llm.is_configured
        if use_llm:
            try:
                llm_res = self.llm.generate_with_tools(
                    system_instruction=NEXORA_SYSTEM_INSTRUCTION,
                    history=[
                        {"role": m.get("role", "user"), "content": m.get("content", "")}
                        for m in history
                    ],
                    user_message=f"[Preferred Currency: {target_curr}] {message}",
                    tool_declarations=TOOL_DECLARATIONS,
                    tool_executor=executor,
                    max_tool_iterations=4,
                )
                assistant_text = llm_res.text
                model_provider = llm_res.provider
                tool_traces = [
                    {"name": t.name, "arguments": t.arguments}
                    for t in llm_res.tool_traces
                ]
            except Exception as exc:  # noqa: BLE001
                logger.warning("LLM invocation failed, using deterministic analytics fallback: %s", exc)
                assistant_text = ""

        if not assistant_text:
            assistant_text = self._deterministic_fallback(
                message,
                target_curr,
                collected_listings,
                collected_stats,
                debug_filters,
            )

        assistant_text = self._enforce_grounding(assistant_text, collected_listings)
        response_payload = {
            "agent_name": "Nexora",
            "model_provider": model_provider,
            "assistant_message": assistant_text,
            "listings": collected_listings,
            "market_stats": collected_stats,
            "suggested_followups": self._build_followups(debug_filters.get("category"), collected_stats),
            "debug_filters": debug_filters,
        }

        try:
            self.store.append_turn(
                session_id=session_id,
                currency=target_curr,
                user_message=message,
                response_payload=response_payload,
                tool_traces=tool_traces,
                idempotency_key=idem_key,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to persist chat session %s: %s", session_id, exc)

        return response_payload

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        return self.store.get_history(session_id)
