"""Medication label checks available to signed-in patient devices."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.core.auth import Identity, current_device
from app.services import medicine_service as service

router = APIRouter(prefix="/api/escort/patient/medicine", tags=["medicine"])


async def medicine_patient(patient: Annotated[Identity, Depends(current_device)]) -> None:
    if patient.patient_id is None:
        raise HTTPException(403, "当前演示账号未绑定就诊人。")


@router.post(
    "/recognize",
    dependencies=[Depends(medicine_patient)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
)
async def recognize(request: Request, response: Response) -> service.RecognitionResult:
    photo = bytearray()
    async for chunk in request.stream():
        if len(photo) + len(chunk) > service.MAX_PHOTO_BYTES:
            raise HTTPException(413, "照片不能超过 8 MB，请缩小后重试。")
        photo.extend(chunk)
    if not photo:
        raise HTTPException(422, "请选择一张药盒照片。")
    try:
        result = await service.recognize_photo(bytes(photo))
    except service.MedicineError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/review", dependencies=[Depends(medicine_patient)])
async def review(body: service.MedicineReview, response: Response) -> service.ReviewResult:
    response.headers["Cache-Control"] = "no-store"
    return service.review_medicine(body)
