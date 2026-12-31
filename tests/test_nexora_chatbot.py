"""Deterministic unit and API tests for Nexora AI Marketplace Concierge."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.routers import chatbot as chatbot_router_module
from backend.app.services.chatbot_service import (
    InMemoryChatSessionStore,
    NexoraChatbotService,
)
from backend.app.services.llm_client import LLMGenerationResult, ToolCallTrace
from backend.app.services.market_analytics import (
    InMemoryListingRepository,
    ListingRecord,
    MarketAnalyticsService,
    normalize_area_to_sqft,
    normalize_distance_to_km,
)


def _sample_records() -> list[ListingRecord]:
    return [
        # Cars
        ListingRecord(
            id="101",
            title="2021 Porsche 911 Carrera Coupe",
            category="car",
            price=45_000_000,
            currency="LKR",
            location_city="Colombo",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            make="Porsche",
            model="911 Carrera",
            year=2021,
            mileage_km=18_000,
            attributes={"body_type": "coupe", "fuel_type": "petrol", "transmission": "automatic"},
        ),
        ListingRecord(
            id="102",
            title="2020 Porsche Cayenne SUV",
            category="car",
            price=38_000_000,
            currency="LKR",
            location_city="Colombo",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            make="Porsche",
            model="Cayenne",
            year=2020,
            mileage_km=24_000,
            attributes={"body_type": "suv", "fuel_type": "hybrid", "transmission": "automatic"},
        ),
        ListingRecord(
            id="103",
            title="2022 Porsche Macan SUV",
            category="car",
            price=34_000_000,
            currency="LKR",
            location_city="Kandy",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            make="Porsche",
            model="Macan",
            year=2022,
            mileage_km=12_000,
            attributes={"body_type": "suv", "fuel_type": "petrol", "transmission": "automatic"},
        ),
        ListingRecord(
            id="104",
            title="2019 Porsche Macan SUV (Draft - Must Not Appear)",
            category="car",
            price=29_000_000,
            currency="LKR",
            location_city="Colombo",
            location_country="Sri Lanka",
            status="draft",
            moderation_status="approved",
            make="Porsche",
            model="Macan",
            year=2019,
            attributes={"body_type": "suv"},
        ),
        # Properties (Colombo 07, Nawala, Galle)
        ListingRecord(
            id="201",
            title="3-Bed Modern House in Nawala",
            category="real_estate",
            price=29_500_000,
            currency="LKR",
            location_city="Nawala",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            bedrooms=3,
            bathrooms=3.0,
            area_sqft=2400.0,
            attributes={"property_type": "house", "listing_type": "sale"},
        ),
        ListingRecord(
            id="202",
            title="3-Bed Garden Home in Nawala",
            category="real_estate",
            price=32_000_000,
            currency="LKR",
            location_city="Nawala",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            bedrooms=3,
            bathrooms=2.5,
            area_sqft=2600.0,
            attributes={"property_type": "house", "listing_type": "sale"},
        ),
        ListingRecord(
            id="203",
            title="3-Bed Residence in Thalawathugoda",
            category="real_estate",
            price=27_000_000,
            currency="LKR",
            location_city="Thalawathugoda",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            bedrooms=3,
            bathrooms=3.0,
            area_sqft=2500.0,
            attributes={"property_type": "house", "listing_type": "sale"},
        ),
        ListingRecord(
            id="204",
            title="Spam Sentinel Price House",
            category="real_estate",
            price=1.0,
            currency="LKR",
            location_city="Nawala",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            bedrooms=3,
            bathrooms=2.0,
            area_sqft=2000.0,
            attributes={"property_type": "house", "listing_type": "sale"},
        ),
        # Cross-currency USD property
        ListingRecord(
            id="205",
            title="3-Bed Villa in Galle",
            category="real_estate",
            price=100_000,
            currency="USD",  # 30,000,000 LKR at 300 LKR/USD
            location_city="Galle",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            bedrooms=3,
            bathrooms=3.0,
            area_sqft=2500.0,
            attributes={"property_type": "house", "listing_type": "sale"},
        ),
        # Luxury Watches
        ListingRecord(
            id="301",
            title="Rolex Submariner 126610LN",
            category="watch",
            price=14_000,
            currency="USD",
            location_city="Colombo",
            location_country="Sri Lanka",
            status="active",
            moderation_status="approved",
            make="Rolex",
            model="126610LN",
            year=2023,
            attributes={"case_material": "Steel", "movement": "Automatic", "box_and_papers": True},
        ),
    ]


class FakeToolCallingLLM:
    """Mock LLMClient that deterministically invokes backend tools."""

    provider_name = "gemini"

    def __init__(self, tool_name: str, tool_args: dict, reply_template: str) -> None:
        self.tool_name = tool_name
        self.tool_args = tool_args
        self.reply_template = reply_template

    def generate_with_tools(
        self,
        *,
        system_instruction,
        history,
        user_message,
        tool_declarations,
        tool_executor,
        max_tool_iterations=4,
    ) -> LLMGenerationResult:
        out = tool_executor(self.tool_name, self.tool_args)
        sample_n = out.get("sample_size", 0)
        return LLMGenerationResult(
            text=self.reply_template.format(sample_size=sample_n),
            tool_traces=[ToolCallTrace(name=self.tool_name, arguments=self.tool_args, result=out)],
            provider="gemini",
            model="gemini-helium",
        )


def test_car_slot_extraction_and_active_only_filtering():
    repo = InMemoryListingRepository(_sample_records())
    analytics = MarketAnalyticsService(repo=repo)
    llm = FakeToolCallingLLM(
        tool_name="search_listings",
        tool_args={
            "category": "car",
            "brand": "Porsche",
            "body_type": "suv",
            "price_min": 30_000_000,
            "price_max": 40_000_000,
            "currency": "LKR",
        },
        reply_template="Based on {sample_size} active Porsche SUV listings, here are your matches.",
    )
    service = NexoraChatbotService(analytics=analytics, llm_client=llm, session_store=InMemoryChatSessionStore())
    resp = service.chat(session_id="s-car-1", message="Find me a Porsche SUV between 30M and 40M LKR", currency="LKR")

    assert resp["agent_name"] == "Nexora"
    assert resp["debug_filters"]["brand"] == "Porsche"
    assert resp["debug_filters"]["body_type"] == "suv"
    returned_ids = {item["id"] for item in resp["listings"]}
    assert returned_ids == {"102", "103"}  # Draft 104 and Coupe 101 excluded


def test_location_recommendation_without_location_specified():
    repo = InMemoryListingRepository(_sample_records())
    analytics = MarketAnalyticsService(repo=repo)
    llm = FakeToolCallingLLM(
        tool_name="get_location_recommendations",
        tool_args={
            "category": "real_estate",
            "price_min": 25_000_000,
            "price_max": 35_000_000,
            "currency": "LKR",
            "requirements": {"bedrooms_min": 3, "property_type": "house"},
        },
        reply_template="Based on {sample_size} active 3-bedroom house listings, Nawala, Thalawathugoda, and Galle lead.",
    )
    service = NexoraChatbotService(analytics=analytics, llm_client=llm, session_store=InMemoryChatSessionStore())
    resp = service.chat(
        session_id="s-loc-1",
        message="I have a budget of 25M-35M LKR for a 3-bedroom house, where should I buy?",
        currency="LKR",
    )

    recs = resp["market_stats"]["recommendations"]
    assert len(recs) == 3
    nawala = next(r for r in recs if r["location"] == "Nawala")
    assert nawala["sample_size"] == 2  # Spam price=1.0 row excluded from price math
    assert nawala["median_price"] == 30_750_000.0
    assert nawala["avg_price_per_sqft"] is not None
    galle = next(r for r in recs if r["location"] == "Galle")
    assert galle["median_price"] == 30_000_000.0  # $100k USD converted at 300 LKR/USD


def test_zero_result_constraint_relaxation_fallback():
    repo = InMemoryListingRepository(_sample_records())
    analytics = MarketAnalyticsService(repo=repo)
    llm = FakeToolCallingLLM(
        tool_name="search_listings",
        tool_args={
            "category": "car",
            "brand": "Porsche",
            "body_type": "suv",
            "price_min": 30_000_000,
            "price_max": 31_000_000,  # Exact match = 0; +15% = 35.65M catches 103 (34M)
            "currency": "LKR",
        },
        reply_template="0 exact matches; after relaxing constraints, {sample_size} listing matched.",
    )
    service = NexoraChatbotService(analytics=analytics, llm_client=llm, session_store=InMemoryChatSessionStore())
    resp = service.chat(session_id="s-relax-1", message="Porsche SUV 30M-31M LKR", currency="LKR")

    assert resp["market_stats"]["relaxed"] is True
    assert "15%" in (resp["market_stats"]["relaxation_reason"] or "")
    assert len(resp["listings"]) == 1
    assert resp["listings"][0]["id"] == "103"


def test_unit_normalization_and_value_evaluation():
    assert round(normalize_area_to_sqft(10, "perch"), 2) == 2722.50
    assert round(normalize_distance_to_km(100, "miles"), 2) == 160.93

    repo = InMemoryListingRepository(_sample_records())
    analytics = MarketAnalyticsService(repo=repo)
    eval_res = analytics.evaluate_listing_value("203", target_currency="LKR")
    assert eval_res["found"] is True
    assert eval_res["valuation_label"] in {"Undervalued", "Fair Market Value"}
    assert eval_res["sample_size"] >= 3


def test_chatbot_router_persistence_and_idempotency():
    repo = InMemoryListingRepository(_sample_records())
    analytics = MarketAnalyticsService(repo=repo)
    store = InMemoryChatSessionStore()
    llm = FakeToolCallingLLM(
        tool_name="search_listings",
        tool_args={"category": "watch", "brand": "Rolex", "currency": "USD"},
        reply_template="Found {sample_size} active Rolex listing.",
    )
    svc = NexoraChatbotService(analytics=analytics, llm_client=llm, session_store=store)

    app = FastAPI()
    app.include_router(chatbot_router_module.router, prefix="/api/v1")
    original_getter = chatbot_router_module.get_chatbot_service
    chatbot_router_module.get_chatbot_service = lambda: svc
    try:
        client = TestClient(app)
        r1 = client.post(
            "/api/v1/chat",
            json={"session_id": "sess-99", "message": "Show Rolex watches", "currency": "USD"},
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["agent_name"] == "Nexora"
        assert len(body["listings"]) == 1
        assert body["listings"][0]["id"] == "301"

        # Idempotent retry should not duplicate history turns
        r2 = client.post(
            "/api/v1/chat",
            json={"session_id": "sess-99", "message": "Show Rolex watches", "currency": "USD"},
        )
        assert r2.status_code == 200

        hist = client.get("/api/v1/chat/sess-99/history")
        assert hist.status_code == 200
        assert len(hist.json()["messages"]) == 2  # 1 user + 1 assistant
    finally:
        chatbot_router_module.get_chatbot_service = original_getter
