import unicodedata
from pathlib import PureWindowsPath
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field, StringConstraints, model_validator

from zhihu_search import request_zhihu


router = APIRouter(prefix="/zhihu/knowledge", tags=["知乎知识库"])
ALLOWED_EXTENSIONS = set("pdf md txt ppt pptx xlsx xls docx doc webp png jpg mobi epub csv azw3".split())
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class KnowledgeBase(BaseModel):
    KnowledgeBaseID: str
    Name: str
    Description: str | None = None
    Relation: Literal["created", "subscribed", "both"]
    IsDefault: bool
    Visibility: Literal["private", "public"]
    ContentCount: int
    UpdatedAt: int


class Bases(BaseModel):
    Items: list[KnowledgeBase]


class KnowledgeItem(BaseModel):
    RecallContentID: str
    ContentType: str
    Title: str
    Abstract: str | None = None
    CreatedAt: int | None = None
    UpdatedAt: int | None = None
    OriginUrl: str | None = None


class ItemPage(BaseModel):
    Items: list[KnowledgeItem]
    Total: int
    HasMore: bool
    NextCursor: str | None = None


class UploadedFile(BaseModel):
    KnowledgeBaseID: str
    RecallContentID: str
    FileName: str
    FileSize: int
    Title: str | None = None
    Abstract: str | None = None
    OriginUrl: str | None = None


class SearchRequest(BaseModel):
    Query: NonBlank
    KnowledgeBaseIDs: list[NonBlank] = Field(default_factory=list)
    RecallScopes: list[Literal["personal", "subscription", "public"]] = Field(default_factory=list)
    Limit: int = Field(10, ge=1, le=10)

    @model_validator(mode="after")
    def require_search_range(self):
        if not self.KnowledgeBaseIDs and not self.RecallScopes:
            raise ValueError("请至少指定一个知识库 ID 或召回范围")
        return self


class DocumentMatch(BaseModel):
    Content: list[str]
    KnowledgeBaseID: str
    DocName: str
    RecallContentID: str | None = None
    OriginUrl: str | None = None


class Matches(BaseModel):
    Items: list[DocumentMatch]


@router.get("/bases", summary="列出我的知识库", response_model_exclude_unset=True)
def list_bases(scope: Literal["all", "created", "subscribed"] = "all") -> Bases:
    return request_zhihu("knowledge/bases", {"Scope": scope}, Bases)


@router.get("/bases/{knowledge_base_id}/items", summary="分页查看知识库内容", response_model_exclude_unset=True)
def list_items(knowledge_base_id: NonBlank, cursor: str | None = None,
               limit: Annotated[int, Query(ge=1, le=20)] = 20) -> ItemPage:
    if knowledge_base_id in {".", ".."}:
        raise HTTPException(422, "知识库 ID 无效")
    params = {"Limit": limit}
    if cursor is not None:
        params["Cursor"] = cursor
    path = f"knowledge/bases/{quote(knowledge_base_id, safe='')}/items"
    page = request_zhihu(path, params, ItemPage)
    if page.HasMore and (not page.NextCursor or page.NextCursor == cursor):
        raise HTTPException(502, "知乎返回的下一页游标缺失或未更新")
    return page


@router.post("/files", summary="上传文件到知识库", response_model_exclude_unset=True)
def upload_file(file: Annotated[UploadFile, File(description="单文件最大 100 MB")],
                knowledge_base_id: Annotated[NonBlank | None, Form(description="省略时上传到默认知识库")] = None) -> UploadedFile:
    raw_name = file.filename or ""
    if any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in raw_name):
        raise HTTPException(422, "文件名含无效字符")
    name = PureWindowsPath(raw_name).name.strip()
    if len(name.encode("utf-8")) > 255 or PureWindowsPath(name).suffix[1:].lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(422, "文件名过长或文件扩展名不受支持")
    size = file.file.seek(0, 2)
    file.file.seek(0)
    if not size:
        raise HTTPException(422, "文件内容不能为空")
    if size > 100 * 1024 * 1024:
        raise HTTPException(413, "单个文件最大 100 MB")
    return request_zhihu("knowledge/files", {}, UploadedFile, method="POST",
                         files={"File": (name, file.file, "application/octet-stream")},
                         form={"KnowledgeBaseID": knowledge_base_id} if knowledge_base_id else {})


@router.post("/search", summary="检索知识库文档片段", response_model_exclude_unset=True)
def search_knowledge(body: SearchRequest) -> Matches:
    return request_zhihu("knowledge/search", {}, Matches, method="POST", json_body=body.model_dump())
