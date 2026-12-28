import math
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, model_validator


def _rounded_int(value: object) -> int:
    if isinstance(value, bool):
        raise TypeError("value must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("value must be finite")
    return math.floor(number + 0.5)


RoundedInt = Annotated[int, BeforeValidator(_rounded_int)]


def _rounded_rgb(value: object) -> object:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return value
    return tuple(_rounded_int(channel) for channel in value)


RGBColor = Annotated[
    tuple[RoundedInt, RoundedInt, RoundedInt], BeforeValidator(_rounded_rgb)
]


class PageRange(BaseModel):
    start: int = Field(ge=0, description="Inclusive, zero-based page index.")
    end: int = Field(ge=0, description="Inclusive, zero-based page index.")

    @model_validator(mode="after")
    def validate_order(self) -> "PageRange":
        if self.end < self.start:
            raise ValueError("end must be greater than or equal to start")
        return self


class RotateRequest(BaseModel):
    pages: list[int] = Field(min_length=1)
    degrees: int

    @model_validator(mode="after")
    def validate_rotation(self) -> "RotateRequest":
        if self.degrees % 90:
            raise ValueError("degrees must be a multiple of 90")
        return self


class ReorderRequest(BaseModel):
    pages: list[int] = Field(min_length=1)


class DeletePagesRequest(BaseModel):
    pages: list[int] = Field(min_length=1)


class WatermarkRequest(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    pages: list[int] | None = None
    opacity: float = Field(default=0.25, ge=0, le=1)
    font_size: float = Field(default=36, gt=0, le=200)
    color: tuple[float, float, float] = (0.5, 0.5, 0.5)


class FormFillRequest(BaseModel):
    fields: dict[str, str]
    flatten: bool = False


class Rect(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float

    @model_validator(mode="after")
    def validate_area(self) -> "Rect":
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError("rectangle must have positive width and height")
        return self


class RedactionRegion(BaseModel):
    page: int = Field(ge=0)
    rect: Rect


class RedactionRequest(BaseModel):
    regions: list[RedactionRegion] = Field(min_length=1)


class TextInspectionRequest(BaseModel):
    pages: list[int] | None = None


class OCRRequest(BaseModel):
    pages: list[int] | None = None
    languages: str = "ben+eng"
    engine: Literal["tesseract", "paddle"] = "tesseract"
    dpi: int = Field(default=300, ge=72, le=600)
    deskew: bool = True
    denoise: bool = True


class OCRSpan(BaseModel):
    text: str
    rect: Rect
    confidence: float | None = None
    font_family: Literal["serif", "sans-serif", "monospace"] | None = None
    font_weight: Literal[400, 700] | None = None
    italic: bool | None = None
    color: RGBColor | None = None
    baseline: float | None = None


class OCRPageResult(BaseModel):
    page: int
    width: int
    height: int
    spans: list[OCRSpan]


class TextOverlay(BaseModel):
    text: str = Field(min_length=1, max_length=2_000)
    x: RoundedInt = Field(ge=0)
    y: RoundedInt = Field(ge=0)
    font_size: RoundedInt = Field(default=24, ge=1, le=500)
    color: RGBColor = (0, 0, 0)
    font_family: str = "match"
    font_name: str | None = Field(default=None, min_length=1, max_length=200)
    font_weight: Literal[400, 700] = 400
    italic: bool = False
    rotation: float = Field(default=0, ge=-180, le=180)
    baseline_offset: float = Field(default=0, ge=-500, le=500)
    baseline_position: float | None = Field(default=None, ge=0, le=100_000)
    max_width: RoundedInt | None = Field(default=None, ge=1, le=100_000)
    nudge_x: float = Field(default=0, ge=-5000, le=5000)
    nudge_y: float = Field(default=0, ge=-5000, le=5000)
    align: Literal["left", "center", "right"] = "left"
    line_height: float = Field(default=1.3, ge=0.5, le=4)


class ScanPageEdit(BaseModel):
    page: int = Field(ge=0)
    inpaint_regions: list[Rect] = Field(default_factory=list)
    overlays: list[TextOverlay] = Field(default_factory=list)
    ocr_spans: list[OCRSpan] | None = None
