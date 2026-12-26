"""Do not let a research feature flag authorize patient-document OCR egress."""

import hashlib
import secrets
from types import SimpleNamespace
from urllib import request

import fitz
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from packages.shared_utils.vault_crypto import encrypt_document
from services.ai_service.adapters import document_parser
from services.ai_service.core.config import get_settings
from services.ai_service.core.feature_flags import reset_feature_flags_cache
from services.ai_service.core.registry import reset_registry_cache
from services.ai_service.routers import parse


@pytest.mark.parametrize("research_backend", ["http", "auto", "local", "stub"])
def test_actual_product_parse_stays_local_with_research_flag(monkeypatch, tmp_path, research_backend):
    monkeypatch.setenv("USE_UNLIMITED_OCR", "1")
    monkeypatch.setenv("UNLIMITED_OCR_BACKEND", research_backend)
    monkeypatch.setenv("UNLIMITED_OCR_ENDPOINT", "https://nonexistent.invalid/fictional")
    monkeypatch.setenv("USE_IMAGE_QUALITY_MODEL", "0")
    monkeypatch.setenv("USE_ML_NORMALIZER", "0")
    reset_feature_flags_cache()
    reset_registry_cache()
    # Catch construction as well as HTTP dispatch. A failure caught by product
    # code could otherwise silently fall back and hide attempted document egress.
    attempts = []
    def deny(*args, **kwargs):
        attempts.append("research OCR operation")
        raise AssertionError("Product route attempted research OCR")
    monkeypatch.setattr(document_parser.UnlimitedOCRDocumentParser, "__init__", deny)
    monkeypatch.setattr(request, "urlopen", deny)

    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((35, 50), "FICTIONAL QUALITY ASSURANCE LAB - NOT PATIENT DATA")
        page.insert_text((35, 75), "COMPLETE BLOOD COUNT (CBC)")
        page.insert_text((35, 100), "Haemoglobin 13.5 g/dL (12.0 - 16.0)")
        content = pdf.tobytes()
    encryption_key = Fernet.generate_key().decode("ascii")
    service_key = secrets.token_hex(32)
    path = tmp_path / "opaque-report.enc"
    path.write_bytes(encrypt_document(content, encryption_key))
    settings = SimpleNamespace(
        storage_backend="local", storage_root=tmp_path,
        file_encryption_key=encryption_key, internal_service_key=service_key,
    )
    app = FastAPI()
    app.include_router(parse.router)
    app.dependency_overrides[get_settings] = lambda: settings
    body = dict(
        report_id="fictional-qa", owner_id="fictional-owner", storage_path=str(path),
        mime_type="application/pdf", document_kind="report",
        expected_sha256=hashlib.sha256(content).hexdigest(),
    )
    try:
        with TestClient(app) as client:
            assert client.post("/parse", json=body).status_code == 401
            response = client.post("/parse", json=body, headers={"X-Internal-Key": service_key})
        assert response.status_code == 200, response.text
        extracted = {value["test_name"]: value for value in response.json()["values"]}
        assert extracted["Haemoglobin"]["value_numeric"] == 13.5
        assert attempts == []
    finally:
        reset_registry_cache()
        reset_feature_flags_cache()
