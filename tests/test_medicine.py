import uuid
from functools import partial
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import Identity, current_identity
from app.main import create_app
from app.services import medicine_service as service

BASE_PATH = "/api/escort/patient/medicine"


def test_ocr_candidates_require_full_name_and_form() -> None:
    lines = ["布洛芬缓释胶囊", "复方对乙酰氨基酚片", "通用名称：布 洛 芬 片", "布洛芬片"]
    result = service.recognition_result(lines)
    assert result.lines == lines
    assert result.candidates == ["布洛芬片"]


@pytest.mark.parametrize(
    ("name", "strength", "name_check", "strength_check"),
    [
        ("布洛芬片", "0.2g", "matches", "matches"),
        ("布洛芬片", "２００ＭＧ", "matches", "matches"),
        ("布洛芬片", "200毫克/片", "matches", "matches"),
        ("布洛芬片", "100mg", "matches", "differs"),
        ("布洛芬片", "一次1片", "matches", "unverified"),
        ("布洛芬缓释胶囊", "200mg", "differs", "matches"),
    ],
)
def test_order_review_compares_label_fields_independently(
    name: str, strength: str, name_check: str, strength_check: str
) -> None:
    order = service.MedicationOrder(name=name, strength=strength, directions="教学医嘱\n原文第二行")
    result = service.review_medicine(
        service.MedicineReview(
            package=service.MedicineLabel(name="布洛芬片", strength="200mg"), order=order
        )
    )
    assert result.information is not None
    assert result.information.name == "布洛芬片"
    assert result.comparison is not None
    assert result.comparison.name == name_check
    assert result.comparison.strength == strength_check
    assert result.comparison.order == order


def test_review_does_not_return_warnings_for_a_different_form() -> None:
    result = service.review_medicine(
        service.MedicineReview(
            package=service.MedicineLabel(name="布洛芬缓释胶囊", strength="300mg")
        )
    )
    assert result.information is None
    assert result.comparison is None


async def test_photo_and_review_require_a_patient_device() -> None:
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(BASE_PATH + "/recognize", content=b"image")).status_code == 401
        for kind in ("staff", "guardian"):
            app.dependency_overrides[current_identity] = partial(Identity, kind, uuid.uuid4())
            response = await client.post(
                BASE_PATH + "/review", json={"package": {"name": "布洛芬片", "strength": "200mg"}}
            )
            assert response.status_code == 401


async def test_recognize_bounds_upload_before_invoking_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app()
    app.dependency_overrides[current_identity] = lambda: Identity(
        "device", uuid.uuid4(), patient_id=uuid.uuid4()
    )
    monkeypatch.setattr(service, "MAX_PHOTO_BYTES", 4)

    async def recognize(photo: bytes) -> service.RecognitionResult:
        assert photo == b"demo"
        return service.recognition_result(["布洛芬片"])

    monkeypatch.setattr(service, "recognize_photo", recognize)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(BASE_PATH + "/recognize", content=b"")).status_code == 422
        assert (await client.post(BASE_PATH + "/recognize", content=b"large")).status_code == 413
        response = await client.post(BASE_PATH + "/recognize", content=b"demo")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["candidates"] == ["布洛芬片"]


async def test_recognize_handles_unavailable_ocr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(service, "OCR_EXECUTABLE", tmp_path / "missing-ocr")
    with pytest.raises(service.MedicineError) as error:
        await service.recognize_photo(b"photo")
    assert error.value.status_code == 503
