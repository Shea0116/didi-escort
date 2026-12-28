"""Local package OCR and a limited teaching catalogue for checking medication labels."""

import asyncio
import json
import re
import unicodedata
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

OCR_EXECUTABLE = Path(__file__).resolve().parents[2] / ".local" / "medicine-ocr"
MAX_PHOTO_BYTES = 8 * 1024 * 1024
OCR_TIMEOUT_SECONDS = 15
_ocr_slots = asyncio.Semaphore(2)
_strength = re.compile(r"([0-9]{1,6}(?:\.[0-9]{1,6})?)(mg|g|μg|ug|毫克|克|微克)(?:/片)?")
_units_in_mg = {
    "g": Decimal(1000), "克": Decimal(1000),
    "mg": Decimal(1), "毫克": Decimal(1),
    "μg": Decimal(".001"), "ug": Decimal(".001"), "微克": Decimal(".001"),
}

MedicineName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Strength = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
Directions = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
FieldCheck = Literal["matches", "differs", "unverified"]


class MedicineLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: MedicineName
    strength: Strength


class MedicationOrder(MedicineLabel):
    directions: Directions = ""


class MedicineReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package: MedicineLabel
    order: MedicationOrder | None = None


class MedicineInformation(BaseModel):
    name: str
    warnings: tuple[str, ...]
    source_url: str


class OrderCheck(BaseModel):
    order: MedicationOrder
    name: FieldCheck
    strength: FieldCheck


class ReviewResult(BaseModel):
    information: MedicineInformation | None
    comparison: OrderCheck | None
    explanation: str
    questions: list[str]


class RecognitionResult(BaseModel):
    lines: list[str]
    candidates: list[str]


class MedicineError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


_catalogue = {
    item.name: item
    for item in (
        MedicineInformation(
            name="对乙酰氨基酚片",
            warnings=(
                "已知对对乙酰氨基酚或本品其他成分过敏时，禁用。",
                "有肝病或肝病史时，使用前请向医生或药师确认。",
                "复方感冒药也可能含对乙酰氨基酚，请让药师核对是否重复用药。",
            ),
            source_url="https://medlineplus.gov/druginfo/meds/a681004.html",
        ),
        MedicineInformation(
            name="布洛芬片",
            warnings=(
                "已知对布洛芬、阿司匹林或其他非甾体抗炎药过敏时，禁用。",
                "有胃溃疡病史、心肝肾疾病，或正在服用抗凝药，请让医生或药师先核对。",
                "妊娠或计划妊娠时，使用前请向医生或药师确认。",
            ),
            source_url="https://medlineplus.gov/druginfo/meds/a682159.html",
        ),
    )
}


def _normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _milligrams(text: str) -> Decimal | None:
    match = _strength.fullmatch(_normalize(text))
    if match is None:
        return None
    amount, unit = match.groups()
    value = Decimal(amount) * _units_in_mg[unit]
    return value if value > 0 else None


def review_medicine(request: MedicineReview) -> ReviewResult:
    package_name = _normalize(request.package.name)
    comparison = None
    if request.order is not None:
        package_strength = _milligrams(request.package.strength)
        order_strength = _milligrams(request.order.strength)
        strength_check: FieldCheck = "unverified"
        if package_strength is not None and order_strength is not None:
            strength_check = "matches" if package_strength == order_strength else "differs"
        comparison = OrderCheck(
            order=request.order,
            name="matches" if package_name == _normalize(request.order.name) else "differs",
            strength=strength_check,
        )
    explanation = "尚未录入医嘱，只能查看药盒资料。"
    if comparison:
        descriptions = {"matches": "一致", "differs": "有差异", "unverified": "无法换算核对"}
        explanation = f"药名和剂型{descriptions[comparison.name]}，每片含量{descriptions[comparison.strength]}。"
    return ReviewResult(
        information=_catalogue.get(package_name), comparison=comparison,
        explanation=explanation + "每片含量是药品规格，不能据此判断一次吃几片。请向医生或药师确认。",
        questions=[
            "这盒药的通用名和剂型与医嘱相符吗？",
            "包装上的规格怎样换算成医嘱中的每片含量？" if comparison and comparison.strength == "unverified"
            else "这盒药的每片含量是否适合这份医嘱？",
            "根据我的医嘱，每次用多少、间隔多久、用几天？",
        ],
    )


def recognition_result(lines: list[str]) -> RecognitionResult:
    candidates = dict.fromkeys(
        name for line in lines if (name := _normalize(line).removeprefix("通用名称:")) in _catalogue
    )
    return RecognitionResult(lines=lines, candidates=list(candidates))


async def recognize_photo(photo: bytes) -> RecognitionResult:
    if _ocr_slots.locked():
        raise MedicineError(503, "照片识别正在处理其他图片，请稍后重试。")
    async with _ocr_slots:
        try:
            process = await asyncio.create_subprocess_exec(
                str(OCR_EXECUTABLE),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise MedicineError(503, "本机 OCR 暂不可用，你可以手工填写药盒信息。") from exc
        try:
            output, _ = await asyncio.wait_for(process.communicate(photo), OCR_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise MedicineError(503, "识别超时，请重拍清晰的药盒照片或手工填写。") from exc
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
    if process.returncode == 2:
        raise MedicineError(422, "无法读取这张图片，请选择单张 JPG、PNG 或 HEIC 药盒照片。")
    if process.returncode != 0:
        raise MedicineError(503, "本机 OCR 暂不可用，你可以手工填写药盒信息。")
    return recognition_result(json.loads(output))
