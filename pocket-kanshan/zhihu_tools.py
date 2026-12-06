from pathlib import PureWindowsPath
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Header, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field, StringConstraints

from zhihu_search import request_zhihu


router = APIRouter(prefix="/zhihu/tools", tags=["小工具"])
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ReplayKey = Annotated[str | None, Header(alias="Idempotency-Key", pattern=r"^[!-~](?:[ -~]*[!-~])?$",
                                       description="同一操作重试时沿用原值，新任务换一个值")]


class PdfFile(BaseModel):
    file_id: Identifier = Field(description="上传 PDF 返回的文件编号，须在上传后 24 小时内创建任务")


class PresentationRequest(BaseModel):
    resource_url: str = Field(
        pattern=r"^https://(?:www\.zhihu\.com/(?:question/[0-9]+/)?answer/[0-9]+|zhuanlan\.zhihu\.com/p/[0-9]+)/?(?:[?#][^\s]*)?$",
        description="知乎回答或专栏文章的 HTTPS 链接",
    )
    num_pages: int = Field(ge=6, le=21)


class Task(BaseModel):
    task_id: Identifier
    task_status: Literal["pending", "running", "succeeded", "failed"]


class Download(BaseModel):
    url: str
    expires_at_ms: int


class PdfDownload(Download):
    summary: str | None = None


class TaskError(BaseModel):
    code: str
    message: str


class TaskStatus(Task):
    progress: float = Field(ge=0, le=1)
    result: Download | None
    error: TaskError | None


class PdfStatus(TaskStatus):
    result: PdfDownload | None


def task_segment(task_id: str) -> str:
    if task_id in {".", ".."}:
        raise HTTPException(422, "任务编号无效")
    return quote(task_id, safe="")


@router.post("/pdf/files", summary="PDF 解析 · 上传文件")
def upload_pdf(file: Annotated[UploadFile, File(description="PDF 文件，最大 100 MB")]) -> PdfFile:
    name = PureWindowsPath(file.filename or "").name
    size = file.file.seek(0, 2)
    file.file.seek(0)
    if size > 100 * 1024 * 1024:
        raise HTTPException(413, "PDF 最大为 100 MB")
    if not size or not name.lower().endswith(".pdf") or b"%PDF-" not in file.file.read(1024):
        raise HTTPException(422, "请上传有效的非空 PDF 文件")
    file.file.seek(0)
    return request_zhihu("files", {}, PdfFile, method="POST", api_prefix="resources/v1",
                         files={"file": (name, file.file, "application/pdf")})


@router.post("/pdf/tasks", summary="PDF 解析 · 创建任务")
def create_pdf_task(body: PdfFile, response: Response, key: ReplayKey = None) -> Task:
    return request_zhihu("pdf-parse/tasks", {}, Task, method="POST", json_body=body.model_dump(),
                         idempotency_key=key, outgoing=response)


@router.get("/pdf/tasks/{task_id}", summary="PDF 解析 · 查询进度与 JSON 下载链接", response_model_exclude_unset=True)
def pdf_status(task_id: Identifier) -> PdfStatus:
    return request_zhihu(f"pdf-parse/tasks/{task_segment(task_id)}", {}, PdfStatus)


@router.post("/ppt/tasks", summary="PPT 生成 · 创建任务")
def create_ppt_task(body: PresentationRequest, response: Response, key: ReplayKey = None) -> Task:
    return request_zhihu("ppt-generation/tasks", {}, Task, method="POST", json_body=body.model_dump(),
                         idempotency_key=key, outgoing=response)


@router.get("/ppt/tasks/{task_id}", summary="PPT 生成 · 查询进度与 PPTX 下载链接")
def ppt_status(task_id: Identifier) -> TaskStatus:
    return request_zhihu(f"ppt-generation/tasks/{task_segment(task_id)}", {}, TaskStatus)
