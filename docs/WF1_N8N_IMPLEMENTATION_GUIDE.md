# Luxline Workflow 1 (WF-1): Complete Zero-to-Production Guide
**Automated Real Estate Listing Moderation with ResNet-50 + CatBoost + n8n (Zero Token Cost)**

> **Who is this guide for?**  
> This guide assumes you are **brand new to n8n** and deploying ML models into Docker. Every single file, command, UI click, expression, and test is included step-by-step so you can go from your trained `.ipynb` notebook to a **100% working automated workflow** in Luxline—and understand every piece well enough to repeat it for Workflows 2–5.

---

## Table of Contents
1. [How Everything Fits Together (The Big Picture)](#1-how-everything-fits-together-the-big-picture)
2. [n8n Crash Course (Learn the 5 Core Concepts First)](#2-n8n-crash-course-learn-the-5-core-concepts-first)
3. [Part A — Export Your 4 Model Artifacts from Colab](#3-part-a--export-your-4-model-artifacts-from-colab)
4. [Part B — Build the FastAPI ML Inference Service (`ml-service/`)](#4-part-b--build-the-fastapi-ml-inference-service-ml-service)
5. [Part C — Add `ml-inference` and `n8n` to `docker-compose.yml`](#5-part-c--add-ml-inference-and-n8n-to-docker-composeyml)
6. [Part D — Wire Luxline Backend to Trigger n8n](#6-part-d--wire-luxline-backend-to-trigger-n8n)
7. [Part E — Draw Workflow 1 in n8n Step-by-Step (Learn by Building)](#7-part-e--draw-workflow-1-in-n8n-step-by-step-learn-by-building)
8. [Part F — Alternative: Import-Ready WF-1 Workflow JSON](#8-part-f--alternative-import-ready-wf-1-workflow-json)
9. [Part G — End-to-End Testing & Verification](#9-part-g--end-to-end-testing--verification)
10. [Troubleshooting Common Beginner Mistakes](#10-troubleshooting-common-beginner-mistakes)

---

## 1. How Everything Fits Together (The Big Picture)

An `.ipynb` notebook cannot run inside n8n directly. Instead, Luxline uses a **3-part microservice loop** inside Docker:

```text
┌─────────────────────┐    1. POST JSON     ┌──────────────────────┐
│  Luxline Backend    │ ──────────────────> │        n8n           │
│  (FastAPI :8000)    │  /listing-submitted │  (Orchestrator:5678) │
└─────────────────────┘                     └──────────┬───────────┘
          ▲                                            │ 2. POST Listing + Images
          │                                            ▼
          │                                 ┌──────────────────────┐
          │ 4. Approve / Reject             │  ML Inference API    │
          │    via Admin JWT                │  (ResNet50+CatBoost) │
          │                                 │  (FastAPI :8001)     │
          └─────────────────────────────────┴──────────────────────┘
                                             3. Returns score & decision:
                                                - APPROVED (>= 0.90)
                                                - NEEDS_REVIEW (0.40–0.89)
                                                - REJECTED (< 0.40)
```

### Why is this architecture so fast and free?
- **Zero Token Limits:** Everything runs locally inside your own Docker containers (`ml-inference` and `n8n`). No OpenAI, Anthropic, or external API keys required.
- **Exact Model Parity:** Your notebook (`luxline_wf1_hybrid_fixed_(1).ipynb`) trained a **522-feature hybrid model**:
  - `512` visual features (`ResNet-50` 2048-d pooling $\rightarrow$ `PCA(n_components=512)`)
  - `10` tabular features (`price`, `log_price`, `sqft`, `price_per_sqft`, `bedrooms`, `bathrooms`, `seller_verified`, `seller_age_days`, `description_len`, `property_type_code`)
  - Followed by **CatBoost** + **Platt-scaling calibration** (`wf1_score_calibrator.joblib`).

---

## 2. n8n Crash Course (Learn the 5 Core Concepts First)

Before opening n8n, learn these 5 terms—they are 90% of n8n:

| Concept | What It Means in Plain English | Example in WF-1 |
| :--- | :--- | :--- |
| **1. Trigger Node** | The starting block that wakes up the workflow when an event happens. | **Webhook** node listening at `/webhook/listing-submitted`. |
| **2. Action / Logic Nodes** | Blocks that do work: call an API, branch logic, or send a message. | **HTTP Request**, **IF**, **Switch**, **Slack/Telegram**, **Wait**. |
| **3. Connections (Wires)** | Lines dragged from the right dot of one node to the left dot of the next. Data flows left-to-right as JSON items. | `Webhook` $\rightarrow$ `HTTP Request` $\rightarrow$ `Switch`. |
| **4. Expressions (`{{ ... }}`)** | Dynamic variables inside text/URL fields. `$json` means "the output of the *previous* node"; `$('Node Name').item.json` means "the output of a *specific earlier* node". | `{{ $('Webhook').item.json.body.listing_id }}` |
| **5. Test URL vs Production URL** | **Test URL** (`/webhook-test/...`) works *only* when you click **Test workflow** in the editor. **Production URL** (`/webhook/...`) works 24/7 once you flip the **Active** switch ON. | Always point Luxline backend to `/webhook/listing-submitted` (Production) and turn **Active = ON**. |

> **Docker Networking Rule:**  
> Inside Docker, containers do **not** talk to each other using `localhost`. They use their **service name** from `docker-compose.yml`:
> - From your browser on Windows: `http://localhost:5678` (n8n), `http://localhost:8000` (backend), `http://localhost:8001` (ML service).
> - From **inside n8n** to backend: `http://backend:8000`
> - From **inside n8n** to ML service: `http://ml-inference:8001`
> - From **inside backend** to n8n: `http://n8n:5678`

---

## 3. Part A — Export Your 4 Model Artifacts from Colab

From Cell 4 of your notebook, download the 4 files saved in `/content/artifacts/wf1_realestate_hybrid` (or Google Drive `artifacts_wf1_hybrid`) and save them into your Luxline repository under `models/wf1/`:

```text
c:\Users\minin\Music\Projects\Luxline\
└── models\
    └── wf1\
        ├── catboost_realestate_moderation.cbm
        ├── resnet50_realestate_pca_512.joblib
        ├── wf1_score_calibrator.joblib
        └── model_metrics.json
```

Run this in PowerShell from `c:\Users\minin\Music\Projects\Luxline` to create the folders:

```powershell
New-Item -ItemType Directory -Force -Path models\wf1, data, ml-service | Out-Null
```

Copy your 4 downloaded files into `models\wf1\`, then verify they are present:

```powershell
Get-ChildItem models\wf1
```

> **Git Hygiene:** Model binaries (`.cbm`, `.joblib`) and feedback logs (`data/`) should not be pushed to GitHub. Add these lines to `.gitignore`:
> ```text
> models/
> data/
> ```

---

## 4. Part B — Build the FastAPI ML Inference Service (`ml-service/`)

Create the 3 files below inside `c:\Users\minin\Music\Projects\Luxline\ml-service\`.

### 4.1 `ml-service/requirements.txt`
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.10.4
numpy==1.26.4
pandas==2.2.3
joblib==1.4.2
scikit-learn==1.6.1
catboost==1.2.7
torch==2.5.1
torchvision==0.20.1
pillow==11.0.0
opencv-python-headless==4.10.0.84
httpx==0.28.1
```

### 4.2 `ml-service/Dockerfile`
```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install minimal OS libs needed by OpenCV and Pillow
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 libsm6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

# Pre-download ResNet-50 weights into the image so startup is instant & offline-safe
RUN python -c "import torchvision.models as m; m.resnet50(weights=m.ResNet50_Weights.DEFAULT)"

COPY main.py .

EXPOSE 8001
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
```

### 4.3 `ml-service/main.py`
This script reproduces your notebook's exact preprocessing, ResNet-50 embedding extraction, 512-d PCA projection, 10 tabular features, CatBoost prediction, and Platt-scaling calibration (`logit` $\rightarrow$ `calibrator.predict_proba`), plus an optional fast blur/spam guard and feedback logging endpoint:

```python
"""Luxline WF-1 ML Inference Microservice (ResNet-50 + PCA-512 + CatBoost + Calibrator)."""

from __future__ import annotations

import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import catboost as cb
import cv2
import httpx
import joblib
import numpy as np
import torch
import torch.nn as nn
import torchvision.models as models
from fastapi import FastAPI
from PIL import Image, ImageFile
from pydantic import BaseModel

ImageFile.LOAD_TRUNCATED_IMAGES = True

MODEL_DIR = Path(os.getenv("MODEL_WEIGHTS_DIR", "/models/wf1"))
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

EMBED_DIM = 512
MAX_IMGS = 4
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")

app = FastAPI(title="Luxline WF-1 ML Inference Service", version="1.0.0")

# ---------------------------------------------------------------------------
# 1. Load ResNet-50 Backbone + Trained Artifacts Once at Startup
# ---------------------------------------------------------------------------
weights = models.ResNet50_Weights.DEFAULT
resnet = models.resnet50(weights=weights)
resnet.fc = nn.Identity()
resnet.eval().to(DEVICE)
IMAGE_TRANSFORM = weights.transforms()

pca = joblib.load(MODEL_DIR / "resnet50_realestate_pca_512.joblib")
calibrator = joblib.load(MODEL_DIR / "wf1_score_calibrator.joblib")

catboost_model = cb.CatBoostClassifier()
catboost_model.load_model(str(MODEL_DIR / "catboost_realestate_moderation.cbm"))


# ---------------------------------------------------------------------------
# 2. Request / Response Schemas
# ---------------------------------------------------------------------------
class ModerateRequest(BaseModel):
    listing_id: int
    category: str = "real_estate"
    title: str = ""
    price: float = 0.0
    sqft: float = 1.0
    bedrooms: int = 0
    bathrooms: float = 0.0
    seller_id: int | str = 0
    seller_verified: bool = False
    seller_age_days: int = 30
    description: str = ""
    property_type_code: int = 0
    image_urls: list[str] = []


class ModerateResponse(BaseModel):
    listing_id: int
    authenticity_score: float
    raw_score: float
    decision: str          # APPROVED | NEEDS_REVIEW | REJECTED
    images_used: int
    visual_fallback_used: bool
    risk_flags: list[str]
    latency_ms: float


class FeedbackRequest(BaseModel):
    listing_id: int
    human_label: int       # 1 = authentic/approved, 0 = fake/rejected
    reviewer: str = "admin"
    notes: str = ""


# ---------------------------------------------------------------------------
# 3. Helpers Matching Training Notebook Exactly
# ---------------------------------------------------------------------------
def logit(p: float) -> np.ndarray:
    clipped = np.clip(np.asarray([p], dtype=float), 1e-6, 1.0 - 1e-6)
    return np.log(clipped / (1.0 - clipped)).reshape(-1, 1)


def route_authenticity_score(score: float, risk_flags: list[str]) -> str:
    if score >= 0.90 and not risk_flags:
        return "APPROVED"
    if score < 0.40:
        return "REJECTED"
    return "NEEDS_REVIEW"


def load_image_from_source(src: str) -> Image.Image | None:
    """Supports relative Luxline URLs (/api/...), HTTP(S) URLs, and local file paths."""
    try:
        if src.startswith("/"):
            backend_base = os.getenv("BACKEND_INTERNAL_URL", "http://backend:8000").rstrip("/")
            src = f"{backend_base}{src}"
        if src.startswith(("http://", "https://")):
            resp = httpx.get(src, timeout=5.0, follow_redirects=True)
            resp.raise_for_status()
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
        if os.path.exists(src):
            return Image.open(src).convert("RGB")
    except Exception:
        return None
    return None


def check_blur_laplacian(pil_img: Image.Image) -> float:
    gray = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def extract_visual_vector(image_urls: list[str]) -> tuple[np.ndarray, int, list[str]]:
    tensors = []
    flags: list[str] = []
    for url in (image_urls or [])[:MAX_IMGS]:
        img = load_image_from_source(url)
        if img is None:
            continue
        if check_blur_laplacian(img) < 50.0 and "LOW_SHARPNESS_IMAGE" not in flags:
            flags.append("LOW_SHARPNESS_IMAGE")
        tensors.append(IMAGE_TRANSFORM(img))

    if not tensors:
        return np.zeros((1, EMBED_DIM), dtype=np.float32), 0, flags

    batch = torch.stack(tensors).to(DEVICE)
    with torch.no_grad():
        feats_2048 = resnet(batch).cpu().numpy().astype(np.float32)

    pooled_2048 = np.mean(feats_2048, axis=0, keepdims=True)
    proj_512 = pca.transform(pooled_2048).astype(np.float32)
    if proj_512.shape[1] < EMBED_DIM:
        pad = np.zeros((1, EMBED_DIM - proj_512.shape[1]), dtype=np.float32)
        proj_512 = np.hstack([proj_512, pad])
    return proj_512[:, :EMBED_DIM], len(tensors), flags


def build_tabular_vector(req: ModerateRequest) -> np.ndarray:
    price = max(float(req.price or 0.0), 0.0)
    sqft = max(float(req.sqft or 1.0), 1.0)
    log_price = float(np.log1p(price))
    price_per_sqft = float(price / sqft)
    return np.array([[
        price,
        log_price,
        sqft,
        price_per_sqft,
        float(req.bedrooms or 0),
        float(req.bathrooms or 0.0),
        1.0 if req.seller_verified else 0.0,
        float(req.seller_age_days or 0),
        float(len(req.description or "")),
        float(req.property_type_code or 0),
    ]], dtype=np.float32)


# ---------------------------------------------------------------------------
# 4. Endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
def health():
    return {"status": "ok", "service": "luxline-wf1-ml", "device": str(DEVICE)}


@app.post("/v1/moderate", response_model=ModerateResponse)
def moderate_listing(req: ModerateRequest):
    t0 = time.perf_counter()
    risk_flags: list[str] = []

    # Fast NLP policy check for off-platform phone numbers/links
    if re.search(r"(\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}", req.description or ""):
        risk_flags.append("EXTERNAL_CONTACT_IN_DESCRIPTION")

    X_vis, images_used, img_flags = extract_visual_vector(req.image_urls)
    risk_flags.extend(img_flags)
    visual_fallback_used = bool(np.allclose(X_vis, 0.0))
    if visual_fallback_used:
        risk_flags.append("NO_VERIFIED_IMAGES")

    X_tab = build_tabular_vector(req)
    X_in = np.hstack([X_vis, X_tab])  # Shape: (1, 522)

    raw_score = float(catboost_model.predict_proba(X_in)[0, 1])
    calibrated_score = float(calibrator.predict_proba(logit(raw_score))[:, 1][0])
    decision = route_authenticity_score(calibrated_score, risk_flags)

    return ModerateResponse(
        listing_id=req.listing_id,
        authenticity_score=round(calibrated_score, 4),
        raw_score=round(raw_score, 4),
        decision=decision,
        images_used=images_used,
        visual_fallback_used=visual_fallback_used,
        risk_flags=risk_flags,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
    )


@app.post("/v1/feedback")
def log_feedback(req: FeedbackRequest):
    record = {
        "listing_id": req.listing_id,
        "human_label": req.human_label,
        "reviewer": req.reviewer,
        "notes": req.notes,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    out_file = DATA_DIR / "wf1_feedback.jsonl"
    with out_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return {"status": "recorded", "file": str(out_file)}
```

---

## 5. Part C — Add `ml-inference` and `n8n` to `docker-compose.yml`

Open [docker-compose.yml](file:///c:/Users/minin/Music/Projects/Luxline/docker-compose.yml) and make these exact edits:

1. Under `backend:` $\rightarrow$ `environment:`, add:
   ```yaml
      N8N_MODERATION_WEBHOOK_URL: ${N8N_MODERATION_WEBHOOK_URL:-http://n8n:5678/webhook/listing-submitted}
   ```
2. At the bottom of `services:`, add `ml-inference` and `n8n`:
   ```yaml
  ml-inference:
    build:
      context: ./ml-service
      dockerfile: Dockerfile
    container_name: luxline-ml-inference
    environment:
      MODEL_WEIGHTS_DIR: /models/wf1
      DATA_DIR: /data
    volumes:
      - ./models:/models:ro
      - ./data:/data
    ports:
      - "8001:8001"
    restart: unless-stopped

  n8n:
    image: docker.n8n.io/n8nio/n8n:latest
    container_name: luxline-n8n
    ports:
      - "5678:5678"
    environment:
      N8N_HOST: n8n
      N8N_PORT: 5678
      N8N_PROTOCOL: http
      WEBHOOK_URL: http://localhost:5678/
      GENERIC_TIMEZONE: Asia/Colombo
    volumes:
      - n8n_data:/home/node/.n8n
    depends_on:
      - ml-inference
      - backend
    restart: unless-stopped
   ```
3. Under `volumes:` at the very bottom, add:
   ```yaml
  n8n_data:
   ```

Now build and start the stack:

```powershell
docker compose up -d --build
```

Verify all containers are running:

```powershell
docker compose ps
```

Open **`http://localhost:5678`** in your browser and complete n8n's quick local owner setup (email, name, password — stored locally in `n8n_data`, no cloud account needed).

---

## 6. Part D — Wire Luxline Backend to Trigger n8n

Currently, [listings.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/routers/listings.py) saves new listings as `pending`, **but does not notify n8n**.

### 6.1 Add the setting to `backend/app/core/config.py`
In [config.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/core/config.py), inside `class Settings:`, add:

```python
    n8n_moderation_webhook_url: str = os.getenv("N8N_MODERATION_WEBHOOK_URL", "").strip()
```

### 6.2 Fire a background webhook from `backend/app/routers/listings.py`
Luxline already has `requests==2.32.3` in [requirements.txt](file:///c:/Users/minin/Music/Projects/Luxline/requirements.txt). Add a `BackgroundTasks` helper so the user's `POST /api/v1/listings` returns immediately while n8n runs asynchronously:

1. At the top of [listings.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/routers/listings.py), import `BackgroundTasks` from `fastapi`, `requests`, and `settings`:
   ```python
   from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
   import requests
   from backend.app.core.config import settings
   ```
2. Add this helper function above `create_listing`:
   ```python
   def _dispatch_moderation_webhook(payload: dict) -> None:
       if not settings.n8n_moderation_webhook_url:
           return
       try:
           requests.post(settings.n8n_moderation_webhook_url, json=payload, timeout=5)
       except Exception:
           pass  # Best-effort: listing remains in pending queue for manual admin review
   ```
3. Update `create_listing` to accept `background_tasks: BackgroundTasks` and schedule the webhook right after `db.refresh(listing)`:
   ```python
   seller_age_days = max(1, (datetime.utcnow() - current_user.created_at).days) if current_user.created_at else 30
   background_tasks.add_task(
       _dispatch_moderation_webhook,
       {
           "listing_id": listing.id,
           "category": listing.category.value,
           "title": listing.title,
           "price": float(listing.price or 0.0),
           "sqft": float(listing.square_footage or 1.0),
           "bedrooms": int(listing.bedrooms or 0),
           "bathrooms": float(listing.bathrooms or 0.0),
           "seller_id": current_user.id,
           "seller_verified": bool(current_user.is_email_verified),
           "seller_age_days": seller_age_days,
           "description": listing.description or "",
           "property_type_code": 0,
           "image_urls": [m.url for m in payload.media_items],
       },
   )
   ```
4. **Also wire Broker Portal listings (optional but recommended):**  
   If brokers publish listings via [backend/app/broker/api/listings.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/broker/api/listings.py#L139-L147) (`publish_broker_listing`), add `background_tasks: BackgroundTasks` there too and call `_dispatch_moderation_webhook(...)` with `result.listing_id`, `result.category`, `result.title`, `result.price`, `result.description`, and `result.photos` whenever `result` is returned.
5. Rebuild the backend container so the change takes effect:
   ```powershell
   docker compose up -d --build backend
   ```

---

## 7. Part E — Draw Workflow 1 in n8n Step-by-Step (Learn by Building)

Open **`http://localhost:5678`**, click **+ Create Workflow**, and name it **`Luxline - WF1 Real Estate Moderation`**.

Follow these **9 steps** to draw the entire canvas from left to right:

```text
[1. Webhook] ─> [2. IF Real Estate] ─(True)─> [3. Run ML Model] ─> [4. Admin Login] ─> [5. Switch Decision]
                                                                                             ├── APPROVED ──> [6A. Approve Listing]
                                                                                             ├── NEEDS_REVIEW ─> [6B. Telegram/Slack] ─> [7. Wait] ─> [8. IF Approve] ─> [Approve/Reject] ─> [9. ML Feedback]
                                                                                             └── REJECTED ──> [6C. Reject Listing]
```

### Node 1: `Webhook` (Trigger)
1. Click **Add first step** $\rightarrow$ search **Webhook** $\rightarrow$ select it.
2. Set:
   - **HTTP Method:** `POST`
   - **Path:** `listing-submitted`
   - **Respond:** `Immediately`
3. Click **Back to canvas**.

### Node 2: `IF` (Category Guard)
Your model was trained on **real estate** listings. Other categories (`car`, `yacht`, `watch`, etc.) should not be scored by a real-estate model.
1. Click the **`+`** on the right of the `Webhook` node $\rightarrow$ search **IF**.
2. Rename it to `Is Real Estate?`.
3. Condition:
   - **Value 1:** `{{ $json.body.category }}`
   - **Operator:** `String` $\rightarrow$ `is equal to`
   - **Value 2:** `real_estate`

### Node 3: `HTTP Request` (Call Your ResNet-50 + CatBoost Model)
1. Click **`+`** on the **`true`** output of `Is Real Estate?` $\rightarrow$ search **HTTP Request**.
2. Rename it to `Run ResNet50 + CatBoost`.
3. Set:
   - **Method:** `POST`
   - **URL:** `http://ml-inference:8001/v1/moderate`
   - **Send Body:** ON $\rightarrow$ **Body Content Type:** `JSON` $\rightarrow$ **Specify Body:** `Using JSON`
   - **JSON:** *(Use `JSON.stringify(...)` for text fields so quotes and newlines in property descriptions never break JSON)*
     ```json
     {
       "listing_id": {{ $json.body.listing_id }},
       "category": {{ JSON.stringify($json.body.category || "real_estate") }},
       "title": {{ JSON.stringify($json.body.title || "") }},
       "price": {{ $json.body.price || 0 }},
       "sqft": {{ $json.body.sqft || 1 }},
       "bedrooms": {{ $json.body.bedrooms || 0 }},
       "bathrooms": {{ $json.body.bathrooms || 0 }},
       "seller_id": {{ $json.body.seller_id || 0 }},
       "seller_verified": {{ $json.body.seller_verified || false }},
       "seller_age_days": {{ $json.body.seller_age_days || 30 }},
       "description": {{ JSON.stringify($json.body.description || "") }},
       "property_type_code": {{ $json.body.property_type_code || 0 }},
       "image_urls": {{ JSON.stringify($json.body.image_urls || []) }}
     }
     ```

### Node 4: `HTTP Request` (Get Super Admin JWT Token)
Luxline's `/admin/moderation/listings/{id}/approve` and `/reject` endpoints require a `super_admin` JWT ([admin_moderation.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/routers/admin_moderation.py#L25-L58)). Because `super_admin` skips 2FA ([auth.py](file:///c:/Users/minin/Music/Projects/Luxline/backend/app/routers/auth.py#L123-L142)), n8n can log in directly:
1. Click **`+`** after `Run ResNet50 + CatBoost` $\rightarrow$ **HTTP Request**.
2. Rename it to `Admin Login`.
3. Set:
   - **Method:** `POST`
   - **URL:** `http://backend:8000/api/v1/auth/login`
   - **Send Body:** ON $\rightarrow$ **JSON**:
     ```json
     {
       "email": "admin@example.com",
       "password": "admin123"
     }
     ```
   *(Change the password if you updated it in `.env`.)*

### Node 5: `Switch` (Route on ML Decision)
1. Click **`+`** after `Admin Login` $\rightarrow$ search **Switch**.
2. Rename it to `Decision Router`.
3. Set **Mode:** `Rules`, **Routing Rules** checking `{{ $('Run ResNet50 + CatBoost').item.json.decision }}`:
   - **Rule 0:** equals `APPROVED` (Output 0)
   - **Rule 1:** equals `NEEDS_REVIEW` (Output 1)
   - **Rule 2:** equals `REJECTED` (Output 2)

### Node 6A (Output 0 — `APPROVED`): `HTTP Request` (`Auto-Approve Listing`)
1. Click **`+`** on Output 0 (`APPROVED`) $\rightarrow$ **HTTP Request**.
2. Set:
   - **Method:** `POST`
   - **URL:** `=http://backend:8000/api/v1/admin/moderation/listings/{{ $('Webhook').item.json.body.listing_id }}/approve`
   - **Send Headers:** ON $\rightarrow$ Name: `Authorization`, Value: `=Bearer {{ $('Admin Login').item.json.access_token }}`

### Node 6C (Output 2 — `REJECTED`): `HTTP Request` (`Auto-Reject Listing`)
1. Click **`+`** on Output 2 (`REJECTED`) $\rightarrow$ **HTTP Request**.
2. Set:
   - **Method:** `POST`
   - **URL:** `=http://backend:8000/api/v1/admin/moderation/listings/{{ $('Webhook').item.json.body.listing_id }}/reject`
   - **Send Headers:** ON $\rightarrow$ Name: `Authorization`, Value: `=Bearer {{ $('Admin Login').item.json.access_token }}`

### Nodes 6B $\rightarrow$ 9 (Output 1 — `NEEDS_REVIEW` Human-in-the-Loop)
*(You can also connect the `false` output of `Is Real Estate?` to this branch!)*

> **How to set up Telegram (Free, 2 minutes) or Slack Credentials in n8n:**
> - **Telegram (easiest):** Open Telegram $\rightarrow$ message `@BotFather` $\rightarrow$ send `/newbot` $\rightarrow$ copy the **Bot Token**. Message your new bot once, then visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` to copy your `chat.id`. In n8n, open **Telegram** node $\rightarrow$ **Credential to connect with** $\rightarrow$ **Create New** $\rightarrow$ paste the Bot Token.
> - **Slack:** Create a Slack App at `api.slack.com/apps` $\rightarrow$ **OAuth & Permissions** $\rightarrow$ add `chat:write` scope $\rightarrow$ install to workspace $\rightarrow$ paste the **Bot User OAuth Token** (`xoxb-...`) into n8n's Slack Credential.

1. **Node 6B (`Slack` or `Telegram` or `Discord`):**
   - Send a message to your admin channel containing:
     - Title: `{{ $('Webhook').item.json.body.title }}`
     - Score: `{{ $('Run ResNet50 + CatBoost').item.json.authenticity_score }}`
     - Flags: `{{ $('Run ResNet50 + CatBoost').item.json.risk_flags.join(', ') }}`
     - **Approve Button/Link:** `{{ $execution.resumeUrl }}?action=approve`
     - **Reject Button/Link:** `{{ $execution.resumeUrl }}?action=reject`
2. **Node 7 (`Wait`):**
   - Add a **Wait** node after the notification $\rightarrow$ **Resume:** `On Webhook Call`.
   - *(n8n pauses this execution in memory with 0% CPU until you click one of the two links!)*
3. **Node 8 (`IF`):**
   - Check `{{ $json.query.action }}` equals `approve`.
   - **True** $\rightarrow$ `HTTP Request` calling `/approve` (same as Node 6A).
   - **False** $\rightarrow$ `HTTP Request` calling `/reject` (same as Node 6C).
4. **Node 9 (`HTTP Request` — Feedback Loop):**
   - Connect both branches to `POST http://ml-inference:8001/v1/feedback` with:
     ```json
     {
       "listing_id": {{ $('Webhook').item.json.body.listing_id }},
       "human_label": {{ $('IF').item.json.query.action === 'approve' ? 1 : 0 }},
       "reviewer": "n8n_hitl"
     }
     ```

### Final Click: Activate!
Toggle the **Active** switch at the top-right of the n8n editor from **Inactive** to **Active** and press **Ctrl + S** to save.

---

## 8. Part F — Alternative: Import-Ready WF-1 Workflow JSON

If you want to inspect the core automation immediately, in n8n click **`⋮` (Top Right Menu) $\rightarrow$ Import from File / Clipboard** and paste this JSON (then add your Slack/Telegram node on the `NEEDS_REVIEW` output):

```json
{
  "name": "Luxline - WF1 Real Estate Moderation",
  "nodes": [
    {
      "parameters": {
        "httpMethod": "POST",
        "path": "listing-submitted",
        "responseMode": "onReceived"
      },
      "id": "wf1-webhook",
      "name": "Webhook",
      "type": "n8n-nodes-base.webhook",
      "typeVersion": 2,
      "position": [100, 300]
    },
    {
      "parameters": {
        "conditions": {
          "string": [
            {
              "value1": "={{ $json.body.category }}",
              "operation": "equal",
              "value2": "real_estate"
            }
          ]
        }
      },
      "id": "wf1-if-re",
      "name": "Is Real Estate?",
      "type": "n8n-nodes-base.if",
      "typeVersion": 1,
      "position": [320, 300]
    },
    {
      "parameters": {
        "method": "POST",
        "url": "http://ml-inference:8001/v1/moderate",
        "sendBody": true,
        "specifyBody": "json",
        "jsonBody": "={\n  \"listing_id\": {{ $json.body.listing_id }},\n  \"category\": {{ JSON.stringify($json.body.category || \"real_estate\") }},\n  \"title\": {{ JSON.stringify($json.body.title || \"\") }},\n  \"price\": {{ $json.body.price || 0 }},\n  \"sqft\": {{ $json.body.sqft || 1 }},\n  \"bedrooms\": {{ $json.body.bedrooms || 0 }},\n  \"bathrooms\": {{ $json.body.bathrooms || 0 }},\n  \"seller_id\": {{ $json.body.seller_id || 0 }},\n  \"seller_verified\": {{ $json.body.seller_verified || false }},\n  \"seller_age_days\": {{ $json.body.seller_age_days || 30 }},\n  \"description\": {{ JSON.stringify($json.body.description || \"\") }},\n  \"property_type_code\": {{ $json.body.property_type_code || 0 }},\n  \"image_urls\": {{ JSON.stringify($json.body.image_urls || []) }}\n}"
      },
      "id": "wf1-ml",
      "name": "Run ResNet50 + CatBoost",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [540, 240]
    },
    {
      "parameters": {
        "method": "POST",
        "url": "http://backend:8000/api/v1/auth/login",
        "sendBody": true,
        "specifyBody": "json",
        "jsonBody": "{\n  \"email\": \"admin@example.com\",\n  \"password\": \"admin123\"\n}"
      },
      "id": "wf1-login",
      "name": "Admin Login",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [760, 240]
    },
    {
      "parameters": {
        "dataType": "string",
        "value1": "={{ $('Run ResNet50 + CatBoost').item.json.decision }}",
        "rules": {
          "rules": [
            { "operation": "equal", "value2": "APPROVED" },
            { "operation": "equal", "value2": "NEEDS_REVIEW" },
            { "operation": "equal", "value2": "REJECTED" }
          ]
        }
      },
      "id": "wf1-switch",
      "name": "Decision Router",
      "type": "n8n-nodes-base.switch",
      "typeVersion": 1,
      "position": [980, 240]
    },
    {
      "parameters": {
        "method": "POST",
        "url": "=http://backend:8000/api/v1/admin/moderation/listings/{{ $('Webhook').item.json.body.listing_id }}/approve",
        "sendHeaders": true,
        "headerParameters": {
          "parameters": [
            {
              "name": "Authorization",
              "value": "=Bearer {{ $('Admin Login').item.json.access_token }}"
            }
          ]
        }
      },
      "id": "wf1-approve",
      "name": "Auto-Approve Listing",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [1220, 120]
    },
    {
      "parameters": {
        "method": "POST",
        "url": "=http://backend:8000/api/v1/admin/moderation/listings/{{ $('Webhook').item.json.body.listing_id }}/reject",
        "sendHeaders": true,
        "headerParameters": {
          "parameters": [
            {
              "name": "Authorization",
              "value": "=Bearer {{ $('Admin Login').item.json.access_token }}"
            }
          ]
        }
      },
      "id": "wf1-reject",
      "name": "Auto-Reject Listing",
      "type": "n8n-nodes-base.httpRequest",
      "typeVersion": 4.2,
      "position": [1220, 360]
    }
  ],
  "connections": {
    "Webhook": {
      "main": [[{ "node": "Is Real Estate?", "type": "main", "index": 0 }]]
    },
    "Is Real Estate?": {
      "main": [[{ "node": "Run ResNet50 + CatBoost", "type": "main", "index": 0 }], []]
    },
    "Run ResNet50 + CatBoost": {
      "main": [[{ "node": "Admin Login", "type": "main", "index": 0 }]]
    },
    "Admin Login": {
      "main": [[{ "node": "Decision Router", "type": "main", "index": 0 }]]
    },
    "Decision Router": {
      "main": [
        [{ "node": "Auto-Approve Listing", "type": "main", "index": 0 }],
        [],
        [{ "node": "Auto-Reject Listing", "type": "main", "index": 0 }]
      ]
    }
  }
}
```

---

## 9. Part G — End-to-End Testing & Verification

Run these 3 checks in PowerShell to verify 100% completion:

### Check 1: Test the ML Service Directly
```powershell
Invoke-RestMethod -Uri "http://localhost:8001/health"
```
Then send a test prediction:
```powershell
$body = @{
  listing_id = 999
  category = "real_estate"
  title = "Modern Oceanfront Villa in Galle"
  price = 2500000
  sqft = 6500
  bedrooms = 5
  bathrooms = 6
  seller_id = 1
  seller_verified = $true
  seller_age_days = 450
  description = "Spacious modern villa with private infinity pool and ocean view."
  property_type_code = 1
  image_urls = @()
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "http://localhost:8001/v1/moderate" -ContentType "application/json" -Body $body
```
You should see `authenticity_score`, `decision`, and `latency_ms`.

### Check 2: Test the n8n Webhook Directly
Make sure WF-1 is **Active** in `http://localhost:5678`, then run:
```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:5678/webhook/listing-submitted" -ContentType "application/json" -Body $body
```
Open the **Executions** tab in n8n and verify every node ran green. *(Note: Listing `999` doesn't exist in MongoDB yet, so `/approve` will return `404` on dummy ID `999` — that proves n8n reached Luxline's backend!)*

### Check 3: Live Test in Luxline
1. Open **`http://localhost:5173`**, log in as a seller/broker, and create a real estate listing.
2. Check **Executions** in `http://localhost:5678`.
3. Check **`http://localhost:5173/admin`** (Moderation Queue) — if `decision == "APPROVED"`, the listing is already live on the marketplace without human intervention!

---

## 10. Troubleshooting Common Beginner Mistakes

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| **`404 The requested webhook ... is not registered`** | Workflow is **Inactive**, or you used `/webhook-test/` instead of `/webhook/`. | Flip the **Active** toggle ON in n8n and ensure `N8N_MODERATION_WEBHOOK_URL` ends in `/webhook/listing-submitted`. |
| **`ECONNREFUSED 127.0.0.1:8001` inside n8n** | You used `localhost:8001` inside an n8n HTTP node. | Inside Docker, `localhost` is n8n itself. Always use `http://ml-inference:8001` and `http://backend:8000`. |
| **`401 Unauthorized` on `/approve` or `/reject`** | Missing `Bearer` header or wrong admin password. | Check `Admin Login` node output for `access_token` and verify header is `Authorization: Bearer {{ $('Admin Login').item.json.access_token }}`. |
| **`visual_fallback_used: true` even when images exist** | `image_urls` contains relative paths (like `/uploads/img.jpg`) instead of full URLs (`http://backend:8000/...`). | Prefix relative URLs with `http://backend:8000` before sending to `/v1/moderate`. |
