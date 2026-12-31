# Nexora Schema & Indexing Alignment

## 1. Repository Database Reality
Luxline uses **MongoDB** (`mongoengine` + `pymongo`) in [backend/app/models.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/models.py) and [backend/app/db/session.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/db/session.py) rather than PostgreSQL/SQLAlchemy.

To satisfy Nexora's zero-hallucination, cross-currency, and deterministic analytics requirements without breaking existing Luxline collections:

1. **Core `listings` collection (`Listing`):**
   - Existing fields: `id`, `title`, `category`, `price`, `currency`, `location_city`, `location_country`, `status`, `moderation_status`, `year`, `make`, `model`, `condition`, `bedrooms`, `bathrooms`, `square_footage`, `mileage`, `attributes` (`DictField`), `created_at`.
   - Additive Nexora fields:
     - `price_base` (`FloatField`, normalized to base currency `LKR` or configured `NEXORA_BASE_CURRENCY`)
     - `fx_rate_snapshot` (`FloatField`, FX rate captured at normalization time)
     - `sold_at` (`DateTimeField`)
   - **Compound Indexes added on `listings`:**
     - `("category", "status", "moderation_status", "price_base")` — primary filtered search & budget range scan
     - `("location_city", "category", "status")` — location recommendation grouping
     - `("category", "year")`, `("category", "bedrooms")`, `("category", "mileage")` — segment range filters

2. **`fx_rates` collection (`FxRate`):**
   - Stores currency conversion snapshots (`currency`, `rate_to_usd`, `updated_at`) with safe built-in defaults (`USD`, `LKR`, `GBP`, `EUR`, `AED`) so cross-currency queries never mix raw amounts.

3. **`chat_sessions` collection (`ChatSession`):**
   - Persists multi-turn conversation history, tool call/result traces, and `idempotency_cache` per `session_id` across FastAPI workers.

## 2. Verifying Index Scans (`explain`)
When MongoDB is running, verify that filtered price/category/location queries use an `IXSCAN` rather than a `COLLSCAN` via `mongosh`:

```javascript
db.listings.find({
  category: "real_estate",
  status: "active",
  moderation_status: "approved",
  price_base: { $gte: 25000000, $lte: 35000000 }
}).explain("executionStats");
```
