import os
from time import time
from typing import Literal, TypeVar

import httpx
from fastapi import HTTPException, Response
from pydantic import BaseModel, Field, ValidationError


class SearchItem(BaseModel):
    title: str = Field(validation_alias="Title")
    content_type: str = Field(validation_alias="ContentType")
    content_id: str = Field(validation_alias="ContentID")
    summary: str = Field(validation_alias="ContentText")
    url: str = Field(validation_alias="Url", description="知乎提供的原文链接，包含溯源参数")
    author_name: str = Field(validation_alias="AuthorName")
    vote_up_count: int = Field(validation_alias="VoteUpCount")
    comment_count: int = Field(validation_alias="CommentCount")


class SearchResponse(BaseModel):
    items: list[SearchItem] = Field(validation_alias="Items")
    search_hash_id: str = Field(validation_alias="SearchHashId")
    has_more: bool = Field(validation_alias="HasMore")
    empty_reason: str | None = Field(default=None, validation_alias="EmptyReason")


class GlobalSearchResponse(BaseModel):
    items: list[SearchItem] = Field(validation_alias="Items")
    has_more: bool = Field(validation_alias="HasMore")


class QuestionLink(BaseModel):
    title: str = Field(validation_alias="Title")
    url: str = Field(validation_alias="Url")


class HotListItem(QuestionLink):
    thumbnail_url: str = Field(validation_alias="ThumbnailUrl")
    summary: str = Field(validation_alias="Summary")


class HotListResponse(BaseModel):
    total: int = Field(validation_alias="Total")
    items: list[HotListItem] = Field(validation_alias="Items")


class QuestionRecommendations(BaseModel):
    items: list[QuestionLink] = Field(validation_alias="Items")


Result = TypeVar("Result", bound=BaseModel)


def search_zhihu(query: str, count: int, sort_by: str | None) -> SearchResponse:
    params = {"Query": query, "Count": count}
    if sort_by:
        params["SortBy"] = sort_by
    return request_zhihu("content/zhihu_search", params, SearchResponse)


def search_web(query: str, count: int, filter_expr: str | None, search_db: str) -> GlobalSearchResponse:
    params = {"Query": query, "Count": count, "SearchDB": search_db}
    if filter_expr:
        params["Filter"] = filter_expr
    return request_zhihu("content/global_search", params, GlobalSearchResponse)


def get_hot_list(limit: int) -> HotListResponse:
    return request_zhihu("content/hot_list", {"Limit": limit if 1 <= limit <= 30 else 30}, HotListResponse)


def recommend_questions(query: str | None, count: int) -> QuestionRecommendations:
    params: dict[str, str | int] = {"Count": count}
    if query is not None:
        query = query.strip()
        if not query:
            raise HTTPException(422, "主题不能为空，使用账号画像时请省略 query 参数")
        params["Query"] = query
    return request_zhihu("user/question_recommendations", params, QuestionRecommendations)


def request_zhihu(endpoint: str, params: dict, result_type: type[Result], *,
                  method: Literal["GET", "POST"] = "GET", json_body: dict | None = None,
                  files: dict | None = None, form: dict | None = None,
                  api_prefix: Literal["api/v1", "resources/v1"] = "api/v1",
                  idempotency_key: str | None = None, outgoing: Response | None = None) -> Result:
    secret = os.getenv("ZHIHU_ACCESS_SECRET", "").strip()
    if not secret:
        raise HTTPException(503, "请在后端配置 ZHIHU_ACCESS_SECRET 并重启服务")
    headers = {"Authorization": f"Bearer {secret}", "X-Request-Timestamp": str(int(time()))}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    if files is None:
        headers["Content-Type"] = "application/json"
    try:
        response = httpx.request(
            method,
            f"https://developer.zhihu.com/{api_prefix}/{endpoint}",
            params=params,
            headers=headers, json=json_body, files=files, data=form,
            timeout=180 if files else 10,
        )
    except httpx.TimeoutException as exc:
        if endpoint == "knowledge/files":
            raise HTTPException(504, "上传结果待确认，请先查看知识库内容列表再决定是否重传") from exc
        raise HTTPException(504, "知乎开放平台响应超时") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, "无法连接知乎开放平台") from exc

    try:
        payload = response.json()
    except ValueError:
        payload = None
    code = payload.get("Code") if isinstance(payload, dict) else None
    if code == 40001:
        raise HTTPException(409, "该 Idempotency-Key 已用于不同的请求参数")
    if code == 40002:
        raise HTTPException(404, "文件不存在、已过期或不可访问")
    if code == 40003:
        raise HTTPException(429, "活跃任务数已达上限，请等待已有任务完成")
    if code == 40004:
        raise HTTPException(404, "知识库不存在")
    if code == 40005:
        raise HTTPException(409, "相同文件正在处理中")
    if code == 40006:
        raise HTTPException(422, "知乎未能解析文件")
    if code == 50002:
        raise HTTPException(502, "知乎知识库检索失败")
    if code == 30002:
        raise HTTPException(429, "知乎开放平台调用额度不足")
    if code == 30003:
        raise HTTPException(403, "请求被知乎开放平台风控拒绝")
    if response.status_code == 429 or code == 30001:
        raise HTTPException(429, "知乎调用受限，请检查调用频率和剩余额度")
    if response.status_code in (401, 403) or code == 20001:
        raise HTTPException(502, "知乎鉴权失败，请检查后端 Access Secret、接口权限和系统时间")
    if code == 10001 or response.status_code == 400:
        raise HTTPException(422, "知乎请求参数无效或目标内容不可用")
    if not response.is_success or type(code) is not int or code != 0:
        raise HTTPException(502, "知乎开放平台未返回成功结果")
    if outgoing is not None and response.headers.get("Idempotent-Replayed", "").lower() == "true":
        outgoing.headers["Idempotent-Replayed"] = "true"
    try:
        return result_type.model_validate(payload.get("Data"))
    except ValidationError as exc:
        raise HTTPException(502, "知乎开放平台返回的数据格式异常") from exc
