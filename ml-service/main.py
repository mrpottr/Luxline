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
