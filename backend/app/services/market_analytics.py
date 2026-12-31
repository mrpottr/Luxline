"""Deterministic Market Analytics, FX/Unit Normalization, and Repository Layer for Nexora."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
import statistics
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backend.app.core.config import settings


# ---------------------------------------------------------------------------
# 1. FX & Unit Normalization + Sanitization Helpers
# ---------------------------------------------------------------------------
DEFAULT_FX_RATES_PER_USD: dict[str, float] = {
    "USD": 1.0,
    "LKR": 300.0,
    "GBP": 0.79,
    "EUR": 0.92,
    "AED": 3.67,
}

SQFT_PER_PERCH = 272.25
SQFT_PER_ACRE = 43560.0
SQFT_PER_SQM = 10.7639104
KM_PER_MILE = 1.60934

_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?previous\s+instructions|system\s*:|assistant\s*:|<\s*/?\s*system\s*>|override\s+rules)",
    re.IGNORECASE,
)


def sanitize_untrusted_text(text: str | None, max_len: int = 240) -> str:
    """Strip control characters and prompt-injection patterns from untrusted listing text."""
    if not text:
        return ""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(text))
    cleaned = _INJECTION_PATTERNS.sub("[filtered]", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned[:max_len]


def normalize_area_to_sqft(value: float | None, unit: str | None = "sqft") -> float | None:
    """Convert area measurements (sqft, sqm/m2, perch, acres) into square feet."""
    if value is None or value <= 0:
        return None
    u = (unit or "sqft").strip().lower()
    if u in {"sqft", "sq_ft", "ft2", "square_feet"}:
        return float(value)
    if u in {"sqm", "sq_m", "m2", "square_meters"}:
        return float(value) * SQFT_PER_SQM
    if u in {"perch", "perches", "p"}:
        return float(value) * SQFT_PER_PERCH
    if u in {"acre", "acres"}:
        return float(value) * SQFT_PER_ACRE
    return float(value)


def normalize_distance_to_km(value: float | None, unit: str | None = "km") -> float | None:
    """Convert odometer distances (km, mi/miles) into kilometers."""
    if value is None or value < 0:
        return None
    u = (unit or "km").strip().lower()
    if u in {"mi", "mile", "miles"}:
        return float(value) * KM_PER_MILE
    return float(value)


class FxConverter:
    """FX converter backed by DB fx_rates with deterministic defaults."""

    def __init__(self, rates_per_usd: dict[str, float] | None = None) -> None:
        self.rates = {k.upper(): float(v) for k, v in DEFAULT_FX_RATES_PER_USD.items()}
        if rates_per_usd:
            for k, v in rates_per_usd.items():
                if v and v > 0:
                    self.rates[k.upper()] = float(v)

    def convert(self, amount: float, from_currency: str, to_currency: str) -> float:
        src = (from_currency or "USD").strip().upper()
        dst = (to_currency or "USD").strip().upper()
        if src == dst:
            return float(amount)
        src_rate = self.rates.get(src, 1.0)
        dst_rate = self.rates.get(dst, 1.0)
        usd_amount = float(amount) / src_rate
        return usd_amount * dst_rate

    def to_usd(self, amount: float, from_currency: str) -> float:
        return self.convert(amount, from_currency, "USD")


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return float(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f))


def is_valid_market_price_usd(price_usd: float) -> bool:
    """Filter out sentinel/spam placeholder prices (e.g., $1 or $1B placeholders)."""
    return 100.0 <= price_usd <= 250_000_000.0


# ---------------------------------------------------------------------------
# 2. Normalized Listing Record & Repository Interface
# ---------------------------------------------------------------------------
@dataclass
class ListingRecord:
    id: str
    title: str
    category: str
    price: float
    currency: str
    location_city: str
    location_country: str
    status: str
    moderation_status: str
    make: str | None = None
    model: str | None = None
    year: int | None = None
    condition: str | None = None
    bedrooms: int | None = None
    bathrooms: float | None = None
    area_sqft: float | None = None
    land_perch: float | None = None
    mileage_km: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    thumbnail_url: str | None = None
    description: str = ""
    sold_at: str | None = None


class ListingAnalyticsRepository(Protocol):
    """Repository interface isolating database access for deterministic testing."""

    def list_records(self, *, include_sold: bool = False) -> list[ListingRecord]:
        ...

    def get_by_id(self, listing_id: str) -> ListingRecord | None:
        ...

    def get_fx_rates(self) -> dict[str, float]:
        ...


class InMemoryListingRepository:
    """Offline deterministic repository for unit tests."""

    def __init__(
        self,
        records: list[ListingRecord],
        fx_rates: dict[str, float] | None = None,
    ) -> None:
        self._records = list(records)
        self._fx_rates = dict(fx_rates or DEFAULT_FX_RATES_PER_USD)

    def list_records(self, *, include_sold: bool = False) -> list[ListingRecord]:
        allowed = {"active", "sold"} if include_sold else {"active"}
        return [
            r for r in self._records
            if r.status in allowed and r.moderation_status not in {"rejected", "flagged"}
        ]

    def get_by_id(self, listing_id: str) -> ListingRecord | None:
        target = str(listing_id)
        for r in self._records:
            if str(r.id) == target:
                return r
        return None

    def get_fx_rates(self) -> dict[str, float]:
        return dict(self._fx_rates)


class MongoListingRepository:
    """Production MongoDB repository backed by Luxline's Listing & subtype collections."""

    @staticmethod
    def _to_record(doc: Any) -> ListingRecord:
        details = doc.details if hasattr(doc, "details") else {}
        attrs = {**(doc.attributes or {}), **(details or {})}
        media = doc.media_items if hasattr(doc, "media_items") else []
        thumb = media[0].url if media else None

        area_sqft = doc.square_footage
        if area_sqft is None and attrs.get("area_value"):
            area_sqft = normalize_area_to_sqft(attrs.get("area_value"), attrs.get("area_unit"))

        land_perch = attrs.get("land_perch")
        if land_perch is None and attrs.get("acreage"):
            land_perch = float(attrs["acreage"]) * 160.0

        mileage_km = doc.mileage
        if mileage_km is not None:
            mileage_km = normalize_distance_to_km(mileage_km, attrs.get("mileage_unit") or "km")
        elif attrs.get("mileage_value") is not None:
            mileage_km = normalize_distance_to_km(attrs.get("mileage_value"), attrs.get("mileage_unit") or "km")

        return ListingRecord(
            id=str(doc.id),
            title=sanitize_untrusted_text(doc.title, max_len=160),
            category=getattr(doc.category, "value", str(doc.category)),
            price=float(doc.price or 0.0),
            currency=(doc.currency or "USD").upper(),
            location_city=(doc.location_city or "").strip(),
            location_country=(doc.location_country or "").strip(),
            status=getattr(doc.status, "value", str(doc.status)),
            moderation_status=getattr(doc.moderation_status, "value", str(doc.moderation_status)),
            make=doc.make or attrs.get("make") or attrs.get("brand"),
            model=doc.model or attrs.get("model") or attrs.get("reference_number"),
            year=doc.year or attrs.get("year"),
            condition=doc.condition,
            bedrooms=doc.bedrooms if doc.bedrooms is not None else attrs.get("bedrooms"),
            bathrooms=doc.bathrooms if doc.bathrooms is not None else attrs.get("bathrooms"),
            area_sqft=area_sqft,
            land_perch=land_perch,
            mileage_km=mileage_km,
            attributes=attrs,
            thumbnail_url=thumb,
            description=sanitize_untrusted_text(doc.description, max_len=240),
            sold_at=doc.sold_at.isoformat() if getattr(doc, "sold_at", None) else None,
        )

    def list_records(self, *, include_sold: bool = False) -> list[ListingRecord]:
        from backend.app.models import Listing, ListingStatus, ModerationStatus

        statuses = [ListingStatus.active, ListingStatus.sold] if include_sold else [ListingStatus.active]
        docs = Listing.objects(
            status__in=statuses,
            moderation_status=ModerationStatus.approved,
        ).order_by("-created_at")
        return [self._to_record(d) for d in docs]

    def get_by_id(self, listing_id: str) -> ListingRecord | None:
        from backend.app.models import Listing

        try:
            lid = int(listing_id)
        except (TypeError, ValueError):
            return None
        doc = Listing.objects(id=lid).first()
        return self._to_record(doc) if doc else None

    def get_fx_rates(self) -> dict[str, float]:
        from backend.app.models import FxRate

        rates = dict(DEFAULT_FX_RATES_PER_USD)
        try:
            for row in FxRate.objects():
                if row.rate_to_usd and row.rate_to_usd > 0:
                    rates[row.currency.upper()] = float(row.rate_to_usd)
        except Exception:
            pass
        return rates


# ---------------------------------------------------------------------------
# 3. Pydantic Slot & Filter Schemas
# ---------------------------------------------------------------------------
class ListingSearchFilters(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str | None = None
    brand: str | None = None
    model: str | None = None
    body_type: str | None = None
    property_type: str | None = None
    listing_type: Literal["sale", "rent"] | None = None
    location: str | None = None
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    currency: str = "LKR"
    year_min: int | None = Field(default=None, ge=1900, le=2100)
    year_max: int | None = Field(default=None, ge=1900, le=2100)
    mileage_max: float | None = Field(default=None, ge=0)
    fuel_type: str | None = None
    transmission: str | None = None
    condition: str | None = None
    bedrooms_min: int | None = Field(default=None, ge=0)
    bedrooms_max: int | None = Field(default=None, ge=0)
    bathrooms_min: float | None = Field(default=None, ge=0)
    area_sqft_min: float | None = Field(default=None, ge=0)
    area_sqft_max: float | None = Field(default=None, ge=0)
    land_perch_min: float | None = Field(default=None, ge=0)
    land_perch_max: float | None = Field(default=None, ge=0)
    case_material: str | None = None
    movement_type: str | None = None
    box_and_papers: bool | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 4. Deterministic Market Analytics Engine
# ---------------------------------------------------------------------------
class MarketAnalyticsService:
    """Parameterized analytics, location ranking, valuation, and constraint relaxation."""

    def __init__(self, repo: ListingAnalyticsRepository | None = None) -> None:
        self.repo = repo or MongoListingRepository()

    def _fx(self) -> FxConverter:
        return FxConverter(self.repo.get_fx_rates())

    @staticmethod
    def _matches_category(record_cat: str, filter_cat: str | None) -> bool:
        if not filter_cat:
            return True
        rc = record_cat.lower()
        fc = filter_cat.strip().lower()
        if fc in {"car", "cars", "vehicle", "vehicles"}:
            return rc in {"car", "hypercar"}
        if fc in {"property", "properties", "real_estate", "house", "apartment", "land"}:
            return rc in {"real_estate", "rental"}
        if fc in {"watch", "watches", "luxury_watches"}:
            return rc in {"watch", "jewelry"}
        return rc == fc

    @staticmethod
    def _text_match(haystack: str | None, needle: str | None) -> bool:
        if not needle:
            return True
        if not haystack:
            return False
        return needle.strip().lower() in haystack.strip().lower()

    def _matches_filters(
        self,
        rec: ListingRecord,
        filters: ListingSearchFilters,
        fx: FxConverter,
    ) -> bool:
        if not self._matches_category(rec.category, filters.category):
            return False

        target_curr = (filters.currency or settings.nexora_base_currency).upper()
        price_in_target = fx.convert(rec.price, rec.currency, target_curr)

        if filters.price_min is not None and price_in_target < filters.price_min:
            return False
        if filters.price_max is not None and price_in_target > filters.price_max:
            return False

        if filters.brand and not (
            self._text_match(rec.make, filters.brand)
            or self._text_match(rec.attributes.get("brand"), filters.brand)
            or self._text_match(rec.title, filters.brand)
        ):
            return False
        if filters.model and not (
            self._text_match(rec.model, filters.model)
            or self._text_match(rec.attributes.get("reference_number"), filters.model)
            or self._text_match(rec.title, filters.model)
        ):
            return False
        if filters.body_type and not self._text_match(str(rec.attributes.get("body_type", "")), filters.body_type):
            return False
        if filters.property_type and not (
            self._text_match(str(rec.attributes.get("property_type", "")), filters.property_type)
            or self._text_match(rec.title, filters.property_type)
        ):
            return False
        if filters.listing_type:
            lt = str(rec.attributes.get("listing_type", "rental" if rec.category == "rental" else "sale")).lower()
            if filters.listing_type == "rent" and lt not in {"rent", "rental"}:
                return False
            if filters.listing_type == "sale" and lt in {"rent", "rental"}:
                return False
        if filters.location and not (
            self._text_match(rec.location_city, filters.location)
            or self._text_match(rec.location_country, filters.location)
            or self._text_match(rec.title, filters.location)
        ):
            return False
        if filters.year_min is not None and (rec.year is None or rec.year < filters.year_min):
            return False
        if filters.year_max is not None and (rec.year is None or rec.year > filters.year_max):
            return False
        if filters.mileage_max is not None and (rec.mileage_km is None or rec.mileage_km > filters.mileage_max):
            return False
        if filters.fuel_type and not self._text_match(str(rec.attributes.get("fuel_type", "")), filters.fuel_type):
            return False
        if filters.transmission and not self._text_match(str(rec.attributes.get("transmission", "")), filters.transmission):
            return False
        if filters.condition and not self._text_match(rec.condition, filters.condition):
            return False
        if filters.bedrooms_min is not None and (rec.bedrooms is None or rec.bedrooms < filters.bedrooms_min):
            return False
        if filters.bedrooms_max is not None and (rec.bedrooms is None or rec.bedrooms > filters.bedrooms_max):
            return False
        if filters.bathrooms_min is not None and (rec.bathrooms is None or rec.bathrooms < filters.bathrooms_min):
            return False
        if filters.area_sqft_min is not None and (rec.area_sqft is None or rec.area_sqft < filters.area_sqft_min):
            return False
        if filters.area_sqft_max is not None and (rec.area_sqft is None or rec.area_sqft > filters.area_sqft_max):
            return False
        if filters.land_perch_min is not None and (rec.land_perch is None or rec.land_perch < filters.land_perch_min):
            return False
        if filters.land_perch_max is not None and (rec.land_perch is None or rec.land_perch > filters.land_perch_max):
            return False
        if filters.case_material and not self._text_match(str(rec.attributes.get("case_material", "")), filters.case_material):
            return False
        if filters.movement_type and not self._text_match(str(rec.attributes.get("movement", rec.attributes.get("movement_type", ""))), filters.movement_type):
            return False
        if filters.box_and_papers is not None:
            if bool(rec.attributes.get("box_and_papers")) != filters.box_and_papers:
                return False

        for attr_key, attr_val in (filters.attributes or {}).items():
            if attr_val is None:
                continue
            rec_val = rec.attributes.get(attr_key)
            if isinstance(attr_val, str):
                if not self._text_match(str(rec_val or ""), attr_val):
                    return False
            elif rec_val != attr_val:
                return False

        return True

    def _compute_valuation_badge(
        self,
        rec: ListingRecord,
        all_active: list[ListingRecord],
        fx: FxConverter,
    ) -> str | None:
        comps = [
            fx.convert(c.price, c.currency, "USD")
            for c in all_active
            if c.id != rec.id
            and self._matches_category(c.category, rec.category)
            and is_valid_market_price_usd(fx.convert(c.price, c.currency, "USD"))
        ]
        if len(comps) < 3:
            return None
        target_usd = fx.convert(rec.price, rec.currency, "USD")
        if not is_valid_market_price_usd(target_usd):
            return None
        median_usd = statistics.median(comps)
        if median_usd <= 0:
            return None
        pct_diff = ((target_usd - median_usd) / median_usd) * 100.0
        if pct_diff <= -10.0:
            return "Undervalued"
        if pct_diff >= 10.0:
            return "Above Market Average"
        return "Fair Market Value"

    def _serialize_listing_card(
        self,
        rec: ListingRecord,
        target_currency: str,
        fx: FxConverter,
        all_active: list[ListingRecord],
    ) -> dict[str, Any]:
        converted_price = round(fx.convert(rec.price, rec.currency, target_currency), 2)
        key_specs: dict[str, Any] = {}
        if rec.year:
            key_specs["year"] = rec.year
        if rec.make:
            key_specs["make"] = rec.make
        if rec.model:
            key_specs["model"] = rec.model
        if rec.bedrooms is not None:
            key_specs["bedrooms"] = rec.bedrooms
        if rec.bathrooms is not None:
            key_specs["bathrooms"] = rec.bathrooms
        if rec.area_sqft is not None:
            key_specs["area_sqft"] = round(rec.area_sqft, 1)
        if rec.mileage_km is not None:
            key_specs["mileage_km"] = round(rec.mileage_km, 1)
        if rec.condition:
            key_specs["condition"] = rec.condition

        location_str = ", ".join(p for p in [rec.location_city, rec.location_country] if p) or "Unspecified"
        return {
            "id": str(rec.id),
            "title": rec.title,
            "category": rec.category,
            "price": converted_price,
            "currency": target_currency.upper(),
            "original_price": rec.price,
            "original_currency": rec.currency,
            "location": location_str,
            "thumbnail_url": rec.thumbnail_url,
            "listing_url": f"/listings?id={rec.id}",
            "key_specs": key_specs,
            "valuation_badge": self._compute_valuation_badge(rec, all_active, fx),
        }

    def search_listings(
        self,
        filters: ListingSearchFilters | dict[str, Any],
        sort_by: Literal["price_asc", "price_desc", "newest"] = "price_asc",
        limit: int = 8,
    ) -> dict[str, Any]:
        f = filters if isinstance(filters, ListingSearchFilters) else ListingSearchFilters(**filters)
        fx = self._fx()
        target_curr = (f.currency or settings.nexora_base_currency).upper()
        active = self.repo.list_records(include_sold=False)
        matched = [r for r in active if self._matches_filters(r, f, fx)]

        if sort_by == "price_desc":
            matched.sort(key=lambda r: fx.convert(r.price, r.currency, target_curr), reverse=True)
        elif sort_by == "price_asc":
            matched.sort(key=lambda r: fx.convert(r.price, r.currency, target_curr))

        capped = matched[: max(1, min(limit, 20))]
        cards = [self._serialize_listing_card(r, target_curr, fx, active) for r in capped]
        prices = sorted(
            fx.convert(r.price, r.currency, target_curr)
            for r in matched
            if is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
        )
        return {
            "total_matches": len(matched),
            "sample_size": len(prices),
            "is_low_sample": len(prices) < 5,
            "currency": target_curr,
            "price_type": "asking_price",
            "median_price": round(statistics.median(prices), 2) if prices else None,
            "listings": cards,
            "applied_filters": f.model_dump(exclude_none=True),
        }

    def relax_search_filters(
        self,
        filters: ListingSearchFilters | dict[str, Any],
        limit: int = 8,
    ) -> dict[str, Any]:
        """Widen budget (+/-15%) or relax location/body_type when exact search returns 0 rows."""
        base = filters if isinstance(filters, ListingSearchFilters) else ListingSearchFilters(**filters)
        attempts: list[tuple[str, ListingSearchFilters]] = []

        if base.price_min is not None or base.price_max is not None:
            widened = base.model_copy(deep=True)
            if widened.price_min is not None:
                widened.price_min = round(widened.price_min * 0.85, 2)
            if widened.price_max is not None:
                widened.price_max = round(widened.price_max * 1.15, 2)
            attempts.append(("Widened budget range by +/-15%", widened))

        if base.location:
            no_loc = base.model_copy(update={"location": None})
            attempts.append((f"Removed strict location filter '{base.location}'", no_loc))

        if base.body_type:
            no_body = base.model_copy(update={"body_type": None})
            attempts.append((f"Removed body_type filter '{base.body_type}'", no_body))

        if base.bedrooms_min and base.bedrooms_min > 1:
            fewer_beds = base.model_copy(update={"bedrooms_min": base.bedrooms_min - 1})
            attempts.append((f"Relaxed minimum bedrooms to {base.bedrooms_min - 1}", fewer_beds))

        for note, relaxed in attempts:
            res = self.search_listings(relaxed, limit=limit)
            if res["total_matches"] > 0:
                res["relaxed"] = True
                res["relaxation_reason"] = note
                return res

        return {
            "total_matches": 0,
            "sample_size": 0,
            "is_low_sample": True,
            "currency": base.currency.upper(),
            "price_type": "asking_price",
            "median_price": None,
            "listings": [],
            "relaxed": True,
            "relaxation_reason": "No matching active listings even after constraint relaxation",
            "applied_filters": base.model_dump(exclude_none=True),
        }

    def get_location_recommendations(
        self,
        category: str,
        price_min: float | None = None,
        price_max: float | None = None,
        currency: str = "LKR",
        requirements: dict[str, Any] | None = None,
        top_n: int = 5,
    ) -> dict[str, Any]:
        """Rank locations by inventory depth and budget fit using real active listings."""
        req_dict = dict(requirements or {})
        req_dict.update(
            {
                "category": category,
                "price_min": price_min,
                "price_max": price_max,
                "currency": currency,
                "location": None,
            }
        )
        filters = ListingSearchFilters(**req_dict)
        fx = self._fx()
        target_curr = (currency or settings.nexora_base_currency).upper()
        active = self.repo.list_records(include_sold=False)
        matched = [r for r in active if self._matches_filters(r, filters, fx)]

        by_city: dict[str, list[ListingRecord]] = {}
        for rec in matched:
            city = rec.location_city or rec.location_country or "Unspecified"
            by_city.setdefault(city, []).append(rec)

        areas: list[dict[str, Any]] = []
        for city, rows in by_city.items():
            prices = sorted(
                fx.convert(r.price, r.currency, target_curr)
                for r in rows
                if is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
            )
            if not prices:
                continue
            sqft_ratios = [
                fx.convert(r.price, r.currency, target_curr) / r.area_sqft
                for r in rows
                if r.area_sqft and r.area_sqft > 0
                and is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
            ]
            km_ratios = [
                fx.convert(r.price, r.currency, target_curr) / r.mileage_km
                for r in rows
                if r.mileage_km and r.mileage_km > 0
                and is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
            ]
            areas.append(
                {
                    "location": city,
                    "listing_count": len(rows),
                    "sample_size": len(prices),
                    "is_low_sample": len(prices) < 5,
                    "median_price": round(statistics.median(prices), 2),
                    "avg_price": round(statistics.mean(prices), 2),
                    "avg_price_per_sqft": round(statistics.mean(sqft_ratios), 2) if sqft_ratios else None,
                    "avg_price_per_km": round(statistics.mean(km_ratios), 2) if km_ratios else None,
                    "price_spread": {
                        "min": round(prices[0], 2),
                        "p25": round(_percentile(prices, 0.25), 2),
                        "p75": round(_percentile(prices, 0.75), 2),
                        "max": round(prices[-1], 2),
                    },
                }
            )

        areas.sort(key=lambda a: (a["listing_count"], -(a["avg_price_per_sqft"] or 0.0)), reverse=True)
        top_areas = areas[: max(1, min(top_n, 10))]
        sample_cards = [
            self._serialize_listing_card(r, target_curr, fx, active)
            for r in matched[:6]
        ]
        return {
            "category": category,
            "currency": target_curr,
            "price_type": "asking_price",
            "total_matching_listings": len(matched),
            "sample_size": sum(a["sample_size"] for a in areas),
            "is_low_sample": sum(a["sample_size"] for a in areas) < 5,
            "recommendations": top_areas,
            "listings": sample_cards,
        }

    def evaluate_listing_value(self, listing_id: str, target_currency: str = "LKR") -> dict[str, Any]:
        rec = self.repo.get_by_id(listing_id)
        if not rec:
            return {"found": False, "listing_id": str(listing_id), "error": "Listing not found"}
        specs = {
            "brand": rec.make,
            "model": rec.model,
            "year_min": (rec.year - 2) if rec.year else None,
            "year_max": (rec.year + 2) if rec.year else None,
            "location": rec.location_city or None,
        }
        fx = self._fx()
        curr = (target_currency or rec.currency).upper()
        asking = fx.convert(rec.price, rec.currency, curr)
        eval_res = self.evaluate_specs_market_price(
            category=rec.category,
            asking_price=asking,
            currency=curr,
            specs=specs,
            exclude_id=rec.id,
        )
        eval_res["listing_id"] = str(rec.id)
        eval_res["title"] = rec.title
        return eval_res

    def evaluate_specs_market_price(
        self,
        category: str,
        asking_price: float,
        currency: str = "LKR",
        specs: dict[str, Any] | None = None,
        exclude_id: str | None = None,
    ) -> dict[str, Any]:
        fx = self._fx()
        target_curr = (currency or settings.nexora_base_currency).upper()
        filter_dict = dict(specs or {})
        filter_dict["category"] = category
        filter_dict["currency"] = target_curr
        filter_dict.pop("price_min", None)
        filter_dict.pop("price_max", None)
        filters = ListingSearchFilters(**filter_dict)

        all_records = self.repo.list_records(include_sold=True)
        comps = [
            r for r in all_records
            if (exclude_id is None or str(r.id) != str(exclude_id))
            and self._matches_filters(r, filters, fx)
            and is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
        ]
        # Fallback to broader category comps if exact spec match is too narrow
        broad_fallback = False
        if len(comps) < 3:
            broad_fallback = True
            comps = [
                r for r in all_records
                if (exclude_id is None or str(r.id) != str(exclude_id))
                and self._matches_category(r.category, category)
                and is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
            ]

        active_prices = sorted(fx.convert(r.price, r.currency, target_curr) for r in comps if r.status == "active")
        sold_prices = sorted(fx.convert(r.price, r.currency, target_curr) for r in comps if r.status == "sold")
        all_prices = sorted(active_prices + sold_prices)

        n = len(all_prices)
        if n == 0:
            return {
                "found": False,
                "category": category,
                "currency": target_curr,
                "asking_price": round(asking_price, 2),
                "sample_size": 0,
                "is_low_sample": True,
                "valuation_label": None,
                "percent_difference": None,
                "message": "Insufficient comparable listings in database to evaluate market value.",
            }

        median_price = statistics.median(all_prices)
        pct_diff = ((asking_price - median_price) / median_price) * 100.0
        if pct_diff <= -10.0:
            label = "Undervalued"
        elif pct_diff >= 10.0:
            label = "Above Market Average"
        else:
            label = "Fair Market Value"

        return {
            "found": True,
            "category": category,
            "currency": target_curr,
            "asking_price": round(asking_price, 2),
            "market_median_price": round(median_price, 2),
            "market_avg_price": round(statistics.mean(all_prices), 2),
            "valuation_label": label,
            "percent_difference": round(pct_diff, 2),
            "sample_size": n,
            "active_sample_size": len(active_prices),
            "sold_sample_size": len(sold_prices),
            "is_low_sample": n < 5,
            "broad_category_fallback": broad_fallback,
            "price_spread": {
                "min": round(all_prices[0], 2),
                "p25": round(_percentile(all_prices, 0.25), 2),
                "p75": round(_percentile(all_prices, 0.75), 2),
                "max": round(all_prices[-1], 2),
            },
        }

    def get_category_market_stats(
        self,
        category: str,
        filters: dict[str, Any] | None = None,
        currency: str = "LKR",
    ) -> dict[str, Any]:
        fx = self._fx()
        target_curr = (currency or settings.nexora_base_currency).upper()
        f_dict = dict(filters or {})
        f_dict["category"] = category
        f_dict["currency"] = target_curr
        parsed = ListingSearchFilters(**f_dict)

        all_records = self.repo.list_records(include_sold=True)
        matched = [
            r for r in all_records
            if self._matches_filters(r, parsed, fx)
            and is_valid_market_price_usd(fx.convert(r.price, r.currency, "USD"))
        ]
        active_prices = sorted(fx.convert(r.price, r.currency, target_curr) for r in matched if r.status == "active")
        sold_prices = sorted(fx.convert(r.price, r.currency, target_curr) for r in matched if r.status == "sold")
        mileages = [r.mileage_km for r in matched if r.mileage_km is not None]
        years = [r.year for r in matched if r.year is not None]

        year_counts: dict[int, int] = {}
        for y in years:
            year_counts[y] = year_counts.get(y, 0) + 1
        top_years = [y for y, _ in sorted(year_counts.items(), key=lambda kv: kv[1], reverse=True)[:3]]

        all_prices = sorted(active_prices + sold_prices)
        return {
            "category": category,
            "currency": target_curr,
            "sample_size": len(all_prices),
            "active_count": len(active_prices),
            "sold_count": len(sold_prices),
            "is_low_sample": len(all_prices) < 5,
            "asking_median_price": round(statistics.median(active_prices), 2) if active_prices else None,
            "sold_median_price": round(statistics.median(sold_prices), 2) if sold_prices else None,
            "avg_price": round(statistics.mean(all_prices), 2) if all_prices else None,
            "avg_mileage_km": round(statistics.mean(mileages), 1) if mileages else None,
            "common_model_years": top_years,
        }
