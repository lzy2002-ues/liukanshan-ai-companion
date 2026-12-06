import re
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_serializer, field_validator

from zhihu_search import request_zhihu


router = APIRouter(prefix="/zhihu/creator", tags=["知乎创作能力"])


def published_url(content_url: Annotated[str, Query(description="密钥所属账号已发布的知乎作品 HTTPS 链接")]) -> str:
    value = content_url.strip()
    try:
        parts = urlsplit(value)
        valid = (parts.scheme == "https" and parts.netloc.lower() in
                 {"zhihu.com", "www.zhihu.com", "zhuanlan.zhihu.com"} and
                 re.fullmatch(r"/(?:question/[0-9]+/answer|answer|p|pin|zvideo)/[0-9]+/?", parts.path))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(422, "请填写知乎已发布的回答、文章、想法或视频链接")
    return value


DateInput = Annotated[str | None, Query(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", description="YYYY-MM-DD，起止日期须同时填写")]


def date_range(start_date: DateInput = None, end_date: DateInput = None) -> dict[str, str]:
    if start_date is None and end_date is None:
        return {}
    if start_date is None or end_date is None:
        raise HTTPException(422, "开始和结束日期须同时填写")
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    except ValueError as exc:
        raise HTTPException(422, "日期无效") from exc
    if start > end:
        raise HTTPException(422, "结束日期不得早于开始日期")
    return {"StartDate": start_date, "EndDate": end_date}


class Detail(BaseModel):
    ContentType: str
    ContentToken: str
    Url: str
    Title: str
    Body: str = Field(description="原始正文可能包含 HTML，前端请作为纯文本显示或先安全清洗")

    @field_validator("Body")
    @classmethod
    def require_body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("缺少正文")
        return value


class Comment(BaseModel):
    ID: int
    Type: str
    ReplyID: int | None = None
    RootID: int | None = None
    CreatedAt: int
    Content: str = Field(description="评论可能包含 HTML，展示时按不可信文本处理")
    LikeCount: int
    DislikeCount: int
    AuthorToken: str

    @field_serializer("ID", "ReplyID", "RootID", when_used="unless-none")
    def id_as_string(self, value: int) -> str:
        return str(value)


class CommentThread(BaseModel):
    Comment: Comment
    Children: list[Comment]


class PageInfo(BaseModel):
    IsEnd: bool
    Totals: int | None = None
    NextOffset: int | None = None


class CommentPage(BaseModel):
    Items: list[CommentThread]
    Paging: PageInfo


class AccountStats(BaseModel):
    ContentType: str
    Metrics: dict[str, Any] | None = None
    Audience: dict[str, Any] | None = None
    CreationCounts: dict[str, Any] | None = None
    Followers: dict[str, Any] | None = None
    FollowerDetails: dict[str, Any] | None = None
    FollowerProfile: dict[str, Any] | None = None


class ContentStatsItem(BaseModel):
    ContentType: str
    ContentToken: str
    Url: str
    Title: str | None = None
    Metrics: dict[str, Any] | None = None
    Audience: dict[str, Any] | None = None


class ContentStats(BaseModel):
    Items: list[ContentStatsItem]


@router.get("/content-detail", summary="获取本人已发布作品的全文")
def content_detail(content_url: str = Depends(published_url)) -> Detail:
    return request_zhihu("user/content_detail", {"ContentUrl": content_url}, Detail)


@router.get("/content-comments", summary="分页获取本人作品的评论", response_model_exclude_unset=True)
def content_comments(
    content_url: str = Depends(published_url),
    offset: Annotated[int, Query(ge=0, le=2**63-1)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    order: Literal["score", "reverse", "ascending"] = "score",
) -> CommentPage:
    page = request_zhihu("user/content_comments", {
        "ContentUrl": content_url, "Offset": offset, "Limit": limit, "Order": order,
    }, CommentPage)
    if not page.Paging.IsEnd and (page.Paging.NextOffset is None or page.Paging.NextOffset <= offset):
        raise HTTPException(502, "知乎评论分页异常，请停止翻页")
    return page


@router.get("/account-stats", summary="读取创作者账号统计", response_model_exclude_unset=True)
def account_stats(
    content_type: Literal["all", "answer", "article", "pin", "zvideo"] = "all",
    dates: dict = Depends(date_range),
) -> AccountStats:
    return request_zhihu("user/creator_account_stats", {"ContentType": content_type, **dates}, AccountStats)


@router.get("/content-stats", summary="读取本人单篇创作统计", response_model_exclude_unset=True)
def content_stats(content_url: str = Depends(published_url), dates: dict = Depends(date_range)) -> ContentStats:
    return request_zhihu("user/creator_content_stats", {"ContentUrl": content_url, **dates}, ContentStats)
