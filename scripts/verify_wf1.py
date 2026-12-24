"""End-to-end verification smoke test for Luxline WF-1 (Backend + ML Service + n8n)."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"
FEEDBACK_FILE = ROOT_DIR / "data" / "wf1_feedback.jsonl"

ML_BASE = os.getenv("ML_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
BACKEND_BASE = os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8000/api/v1").rstrip("/")
N8N_WEBHOOK_URL = os.getenv(
    "N8N_HOST_WEBHOOK_URL", "http://127.0.0.1:5678/webhook/listing-submitted"
)
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@example.com")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
REACHABLE_PHOTO_URL = "http://frontend:80/image_directory/listing-penthouse.jpg"
UNREACHABLE_PHOTO_URL = "http://127.0.0.1:59999/does-not-exist.jpg"


def load_env_value(key: str) -> str:
    val = os.getenv(key, "").strip()
    if val:
        return val
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    return ""


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict | list | str]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return err.code, raw


def record(results: list[tuple[str, str, str]], name: str, status: str, detail: str) -> None:
    results.append((status, name, detail))
    print(f"[{status}] {name}: {detail}")


def main() -> int:
    results: list[tuple[str, str, str]] = []
    service_token = load_env_value("N8N_SERVICE_TOKEN")
    if not service_token:
        print("[FAIL] Setup: N8N_SERVICE_TOKEN is missing from env and .env")
        return 1

    # ------------------------------------------------------------------
    # 1. ML /health
    # ------------------------------------------------------------------
    try:
        code, body = http_json("GET", f"{ML_BASE}/health", timeout=5.0)
        if code == 200 and isinstance(body, dict) and body.get("status") == "ok":
            record(results, "1. ML /health", "PASS", f"HTTP {code}, device={body.get('device')}")
        else:
            record(results, "1. ML /health", "FAIL", f"HTTP {code}, body={body}")
    except Exception as exc:
        record(results, "1. ML /health", "FAIL", str(exc))

    # ------------------------------------------------------------------
    # 2. /v1/moderate with realistic real-estate sample + reachable photo
    # ------------------------------------------------------------------
    sample_listing = {
        "listing_id": 1001,
        "category": "real_estate",
        "title": "Panoramic Sky Penthouse in Colombo 03",
        "price": 1850000,
        "sqft": 4200,
        "bedrooms": 4,
        "bathrooms": 4.5,
        "seller_id": 1,
        "seller_verified": True,
        "seller_age_days": 540,
        "description": "Luxury ocean-view penthouse with private terrace and concierge.",
        "property_type_code": 1,
        "image_urls": [REACHABLE_PHOTO_URL],
        "extra_webhook_field": "ignored_cleanly",
    }
    try:
        code, body = http_json("POST", f"{ML_BASE}/v1/moderate", payload=sample_listing, timeout=15.0)
        required_keys = {"authenticity_score", "risk_flags", "visual_fallback_used", "images_used"}
        if (
            code == 200
            and isinstance(body, dict)
            and required_keys.issubset(body.keys())
            and isinstance(body["authenticity_score"], (int, float))
            and 0.0 <= float(body["authenticity_score"]) <= 1.0
            and isinstance(body["risk_flags"], list)
            and body["images_used"] >= 1
            and body["visual_fallback_used"] is False
        ):
            record(
                results,
                "2. ML /v1/moderate (reachable photo)",
                "PASS",
                f"score={body['authenticity_score']}, images_used={body['images_used']}, "
                f"fallback={body['visual_fallback_used']}, latency={body.get('latency_ms')}ms",
            )
        else:
            record(results, "2. ML /v1/moderate (reachable photo)", "FAIL", f"HTTP {code}, body={body}")
    except Exception as exc:
        record(results, "2. ML /v1/moderate (reachable photo)", "FAIL", str(exc))

    # ------------------------------------------------------------------
    # 3. /v1/moderate with unreachable photo -> HTTP 200 & fallback=True
    # ------------------------------------------------------------------
    unreachable_sample = {**sample_listing, "listing_id": "1002-str", "image_urls": [UNREACHABLE_PHOTO_URL]}
    try:
        code, body = http_json("POST", f"{ML_BASE}/v1/moderate", payload=unreachable_sample, timeout=10.0)
        if (
            code == 200
            and isinstance(body, dict)
            and body.get("visual_fallback_used") is True
            and body.get("images_used") == 0
        ):
            record(
                results,
                "3. ML /v1/moderate (unreachable photo)",
                "PASS",
                f"HTTP 200, visual_fallback_used=True, score={body.get('authenticity_score')}",
            )
        else:
            record(results, "3. ML /v1/moderate (unreachable photo)", "FAIL", f"HTTP {code}, body={body}")
    except Exception as exc:
        record(results, "3. ML /v1/moderate (unreachable photo)", "FAIL", str(exc))

    # ------------------------------------------------------------------
    # 4. /v1/feedback -> HTTP 200 & new line in data/wf1_feedback.jsonl
    # ------------------------------------------------------------------
    before_lines = (
        len(FEEDBACK_FILE.read_text(encoding="utf-8").splitlines()) if FEEDBACK_FILE.exists() else 0
    )
    feedback_payload = {
        "listing_id": 1001,
        "model_prediction": 0.91,
        "human_ground_truth": 1,
        "reviewer_id": 0,
        "rejection_reason": None,
    }
    try:
        code, body = http_json("POST", f"{ML_BASE}/v1/feedback", payload=feedback_payload, timeout=5.0)
        after_lines = (
            len(FEEDBACK_FILE.read_text(encoding="utf-8").splitlines()) if FEEDBACK_FILE.exists() else 0
        )
        if code == 200 and after_lines == before_lines + 1:
            record(
                results,
                "4. ML /v1/feedback",
                "PASS",
                f"HTTP 200, feedback lines {before_lines} -> {after_lines}",
            )
        else:
            record(
                results,
                "4. ML /v1/feedback",
                "FAIL",
                f"HTTP {code}, lines {before_lines} -> {after_lines}, body={body}",
            )
    except Exception as exc:
        record(results, "4. ML /v1/feedback", "FAIL", str(exc))

    # ------------------------------------------------------------------
    # 5. Backend approve/reject with service token + wrong token + 404
    # ------------------------------------------------------------------
    try:
        login_code, login_body = http_json(
            "POST",
            f"{BACKEND_BASE}/auth/login",
            payload={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            timeout=10.0,
        )
        if login_code != 200 or not isinstance(login_body, dict) or not login_body.get("access_token"):
            record(results, "5. Backend approve/reject", "FAIL", f"Admin login failed: HTTP {login_code} {login_body}")
        else:
            admin_jwt = login_body["access_token"]
            create_code, created = http_json(
                "POST",
                f"{BACKEND_BASE}/listings",
                payload={
                    "title": "WF1 Smoke Test Villa",
                    "description": "Smoke test real estate listing.",
                    "category": "real_estate",
                    "status": "pending",
                    "price": 1500000,
                    "currency": "USD",
                    "bedrooms": 4,
                    "bathrooms": 4.0,
                    "square_footage": 3800,
                    "media_items": [],
                },
                headers={"Authorization": f"Bearer {admin_jwt}"},
                timeout=10.0,
            )
            if create_code != 201 or not isinstance(created, dict) or not created.get("id"):
                record(results, "5. Backend approve/reject", "FAIL", f"Create listing failed: HTTP {create_code} {created}")
            else:
                lid = created["id"]
                svc_headers = {"Authorization": f"Bearer {service_token}"}
                bad_headers = {"Authorization": "Bearer wrong-token-value"}

                bad_code, _ = http_json("POST", f"{BACKEND_BASE}/admin/moderation/listings/{lid}/approve", headers=bad_headers)
                missing_code, _ = http_json("POST", f"{BACKEND_BASE}/admin/moderation/listings/99999999/approve", headers=svc_headers)
                app_code, app_body = http_json("POST", f"{BACKEND_BASE}/admin/moderation/listings/{lid}/approve", headers=svc_headers)
                app2_code, _ = http_json("POST", f"{BACKEND_BASE}/admin/moderation/listings/{lid}/approve", headers=svc_headers)
                rej_code, rej_body = http_json("POST", f"{BACKEND_BASE}/admin/moderation/listings/{lid}/reject", headers=svc_headers)

                ok = (
                    created.get("moderation_status") == "pending"
                    and bad_code in (401, 403)
                    and missing_code == 404
                    and app_code == 200
                    and app2_code == 200
                    and isinstance(app_body, dict)
                    and app_body.get("moderation_status") == "approved"
                    and app_body.get("status") == "active"
                    and rej_code == 200
                    and isinstance(rej_body, dict)
                    and rej_body.get("moderation_status") == "rejected"
                )
                detail = (
                    f"listing_id={lid}, bad_token={bad_code}, unknown_id={missing_code}, "
                    f"approve={app_code}({app_body.get('moderation_status')}/{app_body.get('status')}), "
                    f"idempotent_approve={app2_code}, reject={rej_code}({rej_body.get('moderation_status')})"
                )
                record(results, "5. Backend approve/reject", "PASS" if ok else "FAIL", detail)
    except Exception as exc:
        record(results, "5. Backend approve/reject", "FAIL", str(exc))

    # ------------------------------------------------------------------
    # 6. POST sample listing to n8n webhook (SKIP if 404 / unpublished)
    # ------------------------------------------------------------------
    try:
        wh_code, wh_body = http_json("POST", N8N_WEBHOOK_URL, payload=sample_listing, timeout=10.0)
        if wh_code == 200:
            record(results, "6. n8n webhook /listing-submitted", "PASS", f"HTTP 200, body={wh_body}")
        elif wh_code == 404:
            record(
                results,
                "6. n8n webhook /listing-submitted",
                "SKIP",
                "HTTP 404 from n8n — publish/activate 'Luxline - WF1 Asset Moderation (Discord)' in n8n UI first.",
            )
        else:
            record(results, "6. n8n webhook /listing-submitted", "FAIL", f"HTTP {wh_code}, body={wh_body}")
    except Exception as exc:
        record(results, "6. n8n webhook /listing-submitted", "FAIL", str(exc))

    failed = sum(1 for status, _, _ in results if status == "FAIL")
    passed = sum(1 for status, _, _ in results if status == "PASS")
    skipped = sum(1 for status, _, _ in results if status == "SKIP")
    print(f"\nSummary: {passed} PASS, {skipped} SKIP, {failed} FAIL")
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
