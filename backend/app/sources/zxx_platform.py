"""国家中小学智慧教育平台通道适配器：配置化目录同步、天津版本打分匹配与双模式合规 PDF 拉取。"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urljoin

import httpx

from app.config.loader import ConfigLoader
from app.config.models import ZxxPlatformConfig
from app.db.connection import DatabaseManager
from app.sources.base import (
    DEFAULT_LOCAL_FALLBACK_HINT,
    SourceAccessError,
    ingest_pdf_bytes,
    is_loopback_endpoint,
    normalize_grade,
    normalize_subject,
    sanitize_secret_text,
    sanitize_url,
)
from app.sources.zxx_auth import build_zxx_auth_headers, collect_zxx_secret_values
from app.tianjin.models import TextbookVersionEntry
from app.tianjin.registry import TianjinRegistry

logger = logging.getLogger(__name__)

# 通用学段/学科/年级/册次词集合：用于区分通用标签与真正的出版社版本特征词
_GENERIC_STAGES: tuple[str, ...] = ("小学", "初中", "高中")
_GENERIC_TERMS: tuple[str, ...] = (
    "上册",
    "下册",
    "全一册",
    "必修上册",
    "必修下册",
    "必修第一册",
    "必修第二册",
    "必修第三册",
    "选择性必修上册",
    "选择性必修中册",
    "选择性必修下册",
    "选择性必修第一册",
    "选择性必修第二册",
    "选择性必修第三册",
    "选择性必修第四册",
)
_GENERIC_GRADES: tuple[str, ...] = (
    "一年级",
    "二年级",
    "三年级",
    "四年级",
    "五年级",
    "六年级",
    "七年级",
    "八年级",
    "九年级",
    "高一",
    "高二",
    "高三",
)
_KNOWN_SUBJECTS: tuple[str, ...] = (
    "道德与法治",
    "思想政治",
    "生物学",
    "语文",
    "数学",
    "英语",
    "物理",
    "化学",
    "生物",
    "历史",
    "地理",
    "科学",
)
_KNOWN_PUBLISHERS: tuple[str, ...] = (
    "人教精通版",
    "人教PEP版",
    "人教鄂教版",
    "人教A版",
    "人教B版",
    "统编版",
    "部编版",
    "外研版",
    "教科版",
    "北师大版",
    "苏教版",
    "译林版",
    "沪教版",
    "青岛版",
    "湘教版",
    "鲁教版",
    "粤教版",
    "人教版",
)
# 当期望通用“人教版”时，必须排除这些分支后缀以免误判推荐
_RENJIAO_BRANCH_MARKERS: tuple[str, ...] = ("精通", "pep", "鄂教", "人教a", "人教b", "a版", "b版")
_SHARED_PRESS_NAMES: frozenset[str] = frozenset({"人民教育出版社", "三年级起点"})
_CAPTCHA_HTML_MARKERS: tuple[str, ...] = (
    "<html",
    "<!doctype html",
    "captcha",
    "verify",
    "验证码",
    "人机验证",
    "滑动验证",
    "统一身份认证",
)


def _extract_title(item: dict[str, Any]) -> str:
    """从现行目录条目中提取教材标题。"""
    raw_title = item.get("title")
    if isinstance(raw_title, str) and raw_title.strip():
        return raw_title.strip()
    if isinstance(raw_title, dict):
        zh = raw_title.get("zh-CN") or next(iter(raw_title.values()), "")
        if str(zh).strip():
            return str(zh).strip()

    global_title = item.get("global_title")
    if isinstance(global_title, dict):
        zh = global_title.get("zh-CN") or next(iter(global_title.values()), "")
        if str(zh).strip():
            return str(zh).strip()

    for key in ("name", "resource_name"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_tag_tokens(item: dict[str, Any]) -> tuple[list[str], list[str]]:
    """提取原始 tag_paths 列表以及拆解后的扁平标签关键词列表。"""
    raw_paths: list[str] = []
    flat_tokens: list[str] = []
    seen_paths: set[str] = set()
    seen_tokens: set[str] = set()

    def _add_path(path_val: str) -> None:
        cleaned = path_val.strip()
        if cleaned and cleaned not in seen_paths:
            seen_paths.add(cleaned)
            raw_paths.append(cleaned)
        for segment in cleaned.split("/"):
            seg = segment.strip()
            if seg and seg not in seen_tokens:
                seen_tokens.add(seg)
                flat_tokens.append(seg)

    tag_paths = item.get("tag_paths")
    if isinstance(tag_paths, list):
        for entry in tag_paths:
            if isinstance(entry, str):
                _add_path(entry)

    tag_list = item.get("tag_list")
    if isinstance(tag_list, list):
        for entry in tag_list:
            if isinstance(entry, dict):
                tag_name = entry.get("tag_name") or entry.get("name") or ""
                if isinstance(tag_name, str) and tag_name.strip():
                    _add_path(tag_name)
            elif isinstance(entry, str):
                _add_path(entry)

    tags = item.get("tags")
    if isinstance(tags, list):
        for entry in tags:
            if isinstance(entry, str):
                _add_path(entry)
            elif isinstance(entry, dict):
                tag_name = entry.get("tag_name") or entry.get("name") or ""
                if isinstance(tag_name, str):
                    _add_path(tag_name)

    return raw_paths, flat_tokens


def _infer_stage(explicit: str, search_text: str) -> str:
    """将文本或显式字段映射为标准学段编码 primary / junior / senior。"""
    lowered = explicit.strip().lower()
    if lowered in {"primary", "junior", "senior"}:
        return lowered
    combined = f"{explicit} {search_text}"
    if "小学" in combined or "primary" in combined.lower():
        return "primary"
    if "初中" in combined or "junior" in combined.lower():
        return "junior"
    if "高中" in combined or "senior" in combined.lower():
        return "senior"
    return ""


def _infer_first_match(explicit: str, search_text: str, candidates: tuple[str, ...]) -> str:
    """优先取显式值，否则按候选列表顺序在标签与标题文本中匹配第一项。"""
    if explicit.strip():
        return explicit.strip()
    for candidate in candidates:
        if candidate in search_text:
            return candidate
    return ""


def _infer_publisher_version(explicit: str, tokens: list[str], title: str) -> str:
    """提取教材出版版本标识，优先已知标准版本名称，再回退到含“版”字的标签。"""
    if explicit.strip():
        return explicit.strip()
    combined = " ".join(tokens) + " " + title
    lowered_combined = combined.lower()
    for pub in _KNOWN_PUBLISHERS:
        if pub.lower() in lowered_combined:
            return pub
    for token in tokens:
        if token.endswith("版") and 2 <= len(token) <= 12:
            return token
    matched = re.search(r"([A-Za-z0-9\u4e00-\u9fff]{1,10}版)", title)
    if matched:
        return matched.group(1)
    return ""


def _extract_pdf_url_from_payload(payload: dict[str, Any]) -> str:
    """从平台资源详情或缓存元数据中提取 PDF 下载链接。"""
    for direct_key in ("pdf_url", "download_url", "file_url"):
        val = payload.get(direct_key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    ti_items = payload.get("ti_items")
    if isinstance(ti_items, list):
        fallback_pdf_url = ""
        for item in ti_items:
            if not isinstance(item, dict):
                continue
            fmt = str(item.get("ti_format") or item.get("format") or "").strip().lower()
            flag = str(item.get("ti_file_flag") or "").strip().lower()
            storages = item.get("ti_storages") or item.get("storages")
            candidate_urls: list[str] = []
            if isinstance(storages, list):
                candidate_urls.extend(
                    str(u).strip() for u in storages if isinstance(u, str) and u.strip()
                )
            single_url = item.get("url")
            if isinstance(single_url, str) and single_url.strip():
                candidate_urls.append(single_url.strip())

            if not candidate_urls:
                continue
            if fmt == "pdf" or flag == "pdf":
                return candidate_urls[0]
            if not fallback_pdf_url:
                for cand in candidate_urls:
                    if cand.split("?", 1)[0].lower().endswith(".pdf"):
                        fallback_pdf_url = cand
                        break
        if fallback_pdf_url:
            return fallback_pdf_url

    custom_props = payload.get("custom_properties")
    if isinstance(custom_props, dict):
        return _extract_pdf_url_from_payload(custom_props)
    return ""


def _format_template(template: str, content_id: str) -> str:
    """安全渲染来自配置的 URL 模板，严禁吞掉配置占位符错误。"""
    cleaned = (template or "").strip()
    if not cleaned:
        return ""
    try:
        return cleaned.format(content_id=content_id)
    except Exception as exc:
        raise SourceAccessError(
            code="PROTOCOL_CHANGED",
            message=f"平台 URL 模板配置格式无效: {exc}",
            fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
        ) from exc


def _resolve_part_url(raw_entry: str, catalog_base_url: str, version_url: str) -> str:
    """将分片条目（完整 URL 或相对文件名）结合配置基址解析为完整请求地址。"""
    cleaned = raw_entry.strip()
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned
    base = (catalog_base_url or "").strip()
    if base:
        return f"{base.rstrip('/')}/{cleaned.lstrip('/')}"
    if version_url.lower().startswith(("http://", "https://")):
        return urljoin(version_url, cleaned)
    raise SourceAccessError(
        code="PROTOCOL_CHANGED",
        message="无法解析相对分片目录地址：请配置 zxx_platform.catalog_base_url。",
        fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
    )


def _looks_like_captcha_or_login_html(response: httpx.Response) -> bool:
    """判断响应体是否属于 HTML 验证码、统一认证登录页或 WAF 拦截页。"""
    content_type = response.headers.get("content-type", "").lower()
    head_bytes = response.content[:2048]
    if head_bytes.lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"%PDF-"):
        return False
    text_sample = (
        head_bytes.decode("utf-8", errors="ignore")
        .lstrip("\ufeff\r\n\t ")
        .lower()
    )
    # 明确的 JSON 接口响应且非 HTML 标签开头时直接放行，避免业务字段中的 "verify" 误触发拦截
    if "application/json" in content_type and not text_sample.startswith("<"):
        return False
    if "text/html" in content_type or "application/xhtml" in content_type:
        return True
    return any(marker in text_sample for marker in _CAPTCHA_HTML_MARKERS)


def _version_aliases(publisher_version: str) -> list[str]:
    """为天津映射版本生成高置信度等价版本别称（避免两字截断误伤“义务教育教科书”等书名）。"""
    pub = publisher_version.strip()
    aliases: list[str] = [pub]
    if pub == "统编版":
        aliases.extend(["部编版", "统编", "部编"])
    elif pub == "人教精通版":
        aliases.extend(["精通", "苗兴伟"])
    elif pub == "人教A版":
        aliases.append("A版")
    elif pub == "人教B版":
        aliases.append("B版")
    return aliases


_EDITION_YEAR_RE = re.compile(r"(202\d)年度")


def _detect_edition_info(title: str, tag_paths: list[str]) -> tuple[str, int, bool]:
    """识别教材的新课标与年度版本信息，返回 `(徽章文案, 排序优先级分, 是否属新课标/近期修订版)`。"""
    joined_tags = " ".join(str(t) for t in tag_paths)
    is_new_curr = "2022年版课程标准" in title or "2022年版课程标准" in joined_tags
    years = [int(m) for m in _EDITION_YEAR_RE.findall(f"{title} {joined_tags}")]
    latest_year = max(years) if years else 0

    priority = 0
    if latest_year >= 2023:
        # 2026年度 > 2025年度 > 2024年度 > 2023年度
        priority += 20 + (latest_year - 2023) * 10
    if is_new_curr:
        priority += 25

    if latest_year >= 2023 and is_new_curr:
        return f"{latest_year}年度 · 新课标", priority, True
    if latest_year >= 2023:
        return f"{latest_year}年度", priority, True
    if is_new_curr:
        return "2022新课标修订", priority, True
    return "", 0, False


def _is_version_matched(
    row_publisher: str,
    combined_text: str,
    entry: TextbookVersionEntry,
) -> tuple[bool, int]:
    """判断目录条目是否明确命中天津期望版本，返回 `(是否版本命中, 版本加分)`。"""
    expected = entry.publisher_version.strip()
    row_pub_lower = row_publisher.strip().lower()
    combined_lower = combined_text.lower()
    aliases = _version_aliases(expected)
    generic_set = {*_GENERIC_STAGES, *_GENERIC_TERMS, *_GENERIC_GRADES, *_KNOWN_SUBJECTS, *_SHARED_PRESS_NAMES}
    specific_keywords = [
        kw for kw in entry.zxx_tag_keywords if kw and kw not in generic_set
    ]

    # 针对“人教版”防误伤：若目录自身是人教精通/PEP/鄂教/A/B等分支版本，绝不匹配通用“人教版”
    if expected == "人教版":
        if any(marker in row_pub_lower or marker in combined_lower for marker in _RENJIAO_BRANCH_MARKERS):
            return False, 0
        if "人教版" in row_pub_lower or "人教版" in combined_lower:
            return True, 60
        if not row_pub_lower and "人民教育出版社" in combined_lower:
            return True, 45
        return False, 0

    # 针对人教A版/人教B版防串台
    if expected == "人教A版" and ("人教b" in combined_lower or "b版" in combined_lower):
        if "人教a" not in combined_lower and "a版" not in combined_lower:
            return False, 0

    # 若目录已明确解析出版本号，则必须与目标版本或专属关键词兼容，防止不同版本因书名重合误判
    # 特例：线上平台常将“人教精通版/人教A版/人教B版”的一级出版社标签记为通用“人教版”，
    # 此时放行交由后续精确别称（如“精通”“苗兴伟”“A版”）做二次核验，绝不放行无对应分支标识的普通人教教材。
    if row_pub_lower:
        allow_renjiao_parent = (
            expected.startswith("人教")
            and expected != "人教版"
            and row_pub_lower in {"人教版", "人民教育出版社"}
        )
        compatible_with_row_pub = allow_renjiao_parent or any(
            token.lower() in row_pub_lower or row_pub_lower in token.lower()
            for token in [*aliases, *specific_keywords]
            if token
        )
        if not compatible_with_row_pub:
            return False, 0

    # 1. 强精确版本匹配
    if expected.lower() in row_pub_lower or expected.lower() in combined_lower:
        return True, 60

    # 2. 高置信度等价版本别名匹配（如 统编版 <-> 部编版、人教精通版 <-> 精通）
    for alias in aliases[1:]:
        alias_lower = alias.lower()
        if alias_lower and (alias_lower in row_pub_lower or alias_lower in combined_lower):
            return True, 50

    # 3. 特定专属版本关键词（剔除通用学科/年级/学段词和共享出版社名）
    for kw in specific_keywords:
        if kw.lower() in combined_lower:
            return True, 45

    return False, 0


def _score_tianjin_match(
    row: dict[str, Any],
    candidates: list[TextbookVersionEntry],
) -> tuple[bool, int, str | None]:
    """对照天津教材版本清单对单条目录缓存计算匹配度，返回 `(是否推荐, 匹配分, 版本说明)`。"""
    if not candidates:
        return False, 0, None

    row_stage = str(row.get("stage") or "")
    row_subject = normalize_subject(str(row.get("subject") or ""))
    row_grade = normalize_grade(str(row.get("grade") or ""))
    row_term = str(row.get("term") or "").strip()
    row_publisher = str(row.get("publisher_version") or "").strip()
    tag_paths = row.get("tag_paths") or []
    combined_text = " ".join(
        [
            str(row.get("title") or ""),
            row_publisher,
            str(row.get("grade") or ""),
            row_term,
            *tag_paths,
        ]
    )
    combined_lower = combined_text.lower()

    best_recommended = False
    best_score = -1
    best_label: str | None = None

    for entry in candidates:
        if row_stage:
            if entry.stage != row_stage:
                continue
        else:
            stage_zh = {"primary": "小学", "junior": "初中", "senior": "高中"}.get(entry.stage, "")
            if stage_zh and stage_zh not in combined_text:
                continue

        entry_subject = normalize_subject(entry.subject)
        if row_subject:
            if entry_subject != row_subject:
                continue
        elif entry_subject not in combined_text and entry.subject not in combined_text:
            continue

        version_hit, version_bonus = _is_version_matched(row_publisher, combined_text, entry)

        score = version_bonus
        entry_grade = normalize_grade(entry.grade)
        if row_grade and entry_grade:
            score += 15 if row_grade == entry_grade else -5
        if row_term and entry.term:
            if entry.term == row_term or entry.term in row_term or row_term in entry.term:
                score += 15

        for kw in entry.zxx_tag_keywords:
            if kw and kw.lower() in combined_lower:
                score += 5

        if entry.edition_year and entry.edition_year in combined_text:
            score += 5

        is_rec = version_hit and score >= 45
        rank_tuple = (1 if is_rec else 0, score)
        best_tuple = (1 if best_recommended else 0, best_score)
        if rank_tuple > best_tuple:
            best_recommended = is_rec
            best_score = score
            if is_rec:
                best_label = (
                    f"{entry.publisher_version}（{entry.edition_year}）"
                    if entry.edition_year
                    else entry.publisher_version
                )

    return best_recommended, max(0, best_score), best_label


class ZxxPlatformSource:
    """国家中小学智慧教育平台现行目录同步、天津版本检索与双模式合规凭据拉取适配器。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        tianjin_registry: TianjinRegistry,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._tianjin_registry = tianjin_registry
        self._http_client = http_client

    @asynccontextmanager
    async def _borrow_client(
        self,
        platform_cfg: ZxxPlatformConfig,
        endpoint: str,
    ) -> AsyncIterator[httpx.AsyncClient]:
        """复用外部注入的 AsyncClient，或按配置创建并安全销毁临时客户端（回环地址自动直连）。"""
        if self._http_client is not None:
            yield self._http_client
            return

        client_kwargs: dict[str, Any] = {"follow_redirects": True}
        if platform_cfg.timeout_seconds is not None and platform_cfg.timeout_seconds > 0:
            client_kwargs["timeout"] = platform_cfg.timeout_seconds
        if is_loopback_endpoint(endpoint):
            client_kwargs["trust_env"] = False

        try:
            client = httpx.AsyncClient(**client_kwargs)
        except ImportError as exc:
            raise SourceAccessError(
                code="NETWORK_ERROR",
                message=f"初始化平台 HTTP 客户端失败: {exc}",
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            ) from exc
        async with client:
            yield client

    async def _perform_get(
        self,
        url: str,
        platform_cfg: ZxxPlatformConfig,
        *,
        headers: dict[str, str] | None = None,
        secret_values: list[str] | None = None,
        preview_url: str | None = None,
    ) -> httpx.Response:
        """执行统一受控的 GET 请求，集中处理代理隔离、超时与网络异常脱敏。"""
        request_headers: dict[str, str] = {}
        if platform_cfg.user_agent.strip():
            request_headers["User-Agent"] = platform_cfg.user_agent.strip()
        if headers:
            request_headers.update(headers)

        safe_target = sanitize_url(url)
        secrets_tuple = tuple(secret_values or ())
        try:
            async with self._borrow_client(platform_cfg, url) as client:
                get_kwargs: dict[str, Any] = {"headers": request_headers}
                if (
                    self._http_client is not None
                    and platform_cfg.timeout_seconds is not None
                    and platform_cfg.timeout_seconds > 0
                ):
                    get_kwargs["timeout"] = platform_cfg.timeout_seconds
                return await client.get(url, **get_kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            sanitized = sanitize_secret_text(str(exc), *secrets_tuple)
            logger.warning("请求平台资源 %s 网络/超时异常: %s", safe_target, sanitized)
            raise SourceAccessError(
                code="NETWORK_ERROR",
                message=f"请求平台地址 {safe_target} 失败或超时: {sanitized}",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            ) from exc

    def _collect_platform_secrets(self, platform_cfg: ZxxPlatformConfig) -> dict[str, str]:
        """从配置加载器合并结果与 0600 凭据库汇聚最新平台凭据字段。"""
        merged: dict[str, str] = {}
        try:
            merged.update(self._config_loader.secrets_store.load())
        except (OSError, ValueError, RuntimeError):
            pass

        if platform_cfg.cookie:
            merged["zxx_platform.cookie"] = platform_cfg.cookie
        if platform_cfg.x_nd_auth:
            merged["zxx_platform.x_nd_auth"] = platform_cfg.x_nd_auth
        if platform_cfg.access_token:
            merged["zxx_platform.access_token"] = platform_cfg.access_token
        if platform_cfg.mac_key:
            merged["zxx_platform.mac_key"] = platform_cfg.mac_key
        return merged

    def _raise_for_http_access_error(
        self,
        response: httpx.Response,
        *,
        preview_url: str | None,
        secret_values: list[str],
    ) -> None:
        """根据 HTTP 状态码与响应特征准确映射合规降级错误，绝不尝试绕过限制。"""
        status = response.status_code
        snippet = sanitize_secret_text(response.text[:240], *secret_values)
        if status == 401:
            logger.warning("平台凭据已失效（HTTP 401），响应摘要: %s", snippet)
            raise SourceAccessError(
                code="AUTH_EXPIRED",
                message="平台登录凭据已过期或无效（HTTP 401），请重新更新 Cookie / X-ND-AUTH 或 MAC 凭据。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )
        if status == 403:
            logger.warning("平台访问受限或触发人机验证（HTTP 403），响应摘要: %s", snippet)
            raise SourceAccessError(
                code="CAPTCHA_OR_FORBIDDEN",
                message="平台拒绝访问或触发权限/风控校验（HTTP 403），请前往官方页面核验后手动下载。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )
        if status >= 400:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message=f"平台返回异常 HTTP 状态码 {status}，资源地址可能已变更。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

    def _parse_catalog_entry(
        self,
        item: dict[str, Any],
        preview_url_template: str,
    ) -> tuple[str, str, str, str, str, str, str, str, str, str] | None:
        """将单条平台分片 JSON 对象解析为 platform_catalog_cache 表字段元组。"""
        content_id = str(item.get("content_id") or item.get("id") or "").strip()
        if not content_id:
            return None

        title = _extract_title(item) or content_id
        tag_paths, flat_tokens = _extract_tag_tokens(item)
        custom_props = item.get("custom_properties") if isinstance(item.get("custom_properties"), dict) else {}
        search_text = f"{title} {' '.join(flat_tokens)}"

        explicit_stage = str(item.get("stage") or custom_props.get("stage") or "")
        explicit_grade = str(item.get("grade") or custom_props.get("grade") or "")
        explicit_term = str(item.get("term") or custom_props.get("term") or "")
        explicit_subject = str(item.get("subject") or custom_props.get("subject") or "")
        explicit_pub = str(
            item.get("publisher_version")
            or custom_props.get("publisher_version")
            or custom_props.get("edition")
            or ""
        )

        stage = _infer_stage(explicit_stage, search_text)
        grade = _infer_first_match(explicit_grade, search_text, _GENERIC_GRADES)
        term = _infer_first_match(explicit_term, search_text, _GENERIC_TERMS)
        subject = normalize_subject(_infer_first_match(explicit_subject, search_text, _KNOWN_SUBJECTS))
        publisher_version = _infer_publisher_version(explicit_pub, flat_tokens, title)

        raw_preview = str(item.get("preview_url") or custom_props.get("preview_url") or "").strip()
        preview_url = raw_preview or _format_template(preview_url_template, content_id)

        download_meta: dict[str, Any] = {}
        for meta_key in ("ti_items", "pdf_url", "download_url", "file_url", "custom_properties"):
            if meta_key in item and item[meta_key] is not None:
                download_meta[meta_key] = item[meta_key]

        return (
            content_id,
            title,
            stage,
            grade,
            term,
            subject,
            publisher_version,
            json.dumps(tag_paths, ensure_ascii=False),
            preview_url,
            json.dumps(download_meta, ensure_ascii=False),
        )

    async def sync_catalog(self) -> dict[str, int]:
        """请求配置化的 version_url 获取分片清单，解析后幂等写入 platform_catalog_cache 表。"""
        settings = self._config_loader.load()
        platform_cfg = settings.zxx_platform
        version_url = platform_cfg.version_url.strip()
        if not version_url:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="未配置平台目录版本索引地址 (zxx_platform.version_url)。",
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        version_resp = await self._perform_get(version_url, platform_cfg)
        self._raise_for_http_access_error(version_resp, preview_url=None, secret_values=[])

        try:
            version_payload = version_resp.json()
        except ValueError as exc:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message=f"平台目录索引响应不是合法 JSON: {exc}",
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            ) from exc

        if not isinstance(version_payload, dict) or "urls" not in version_payload:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="平台目录索引缺少预期的 urls 分片字段，平台协议可能已调整。",
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        raw_urls = version_payload.get("urls")
        if isinstance(raw_urls, str):
            part_entries = [part.strip() for part in raw_urls.split(",") if part.strip()]
        elif isinstance(raw_urls, list):
            part_entries = [str(part).strip() for part in raw_urls if str(part).strip()]
        else:
            part_entries = []

        if not part_entries:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="平台目录索引返回的 urls 分片列表为空。",
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        resolved_part_urls = [
            _resolve_part_url(entry, platform_cfg.catalog_base_url, version_url)
            for entry in part_entries
        ]

        parsed_rows: list[tuple[str, str, str, str, str, str, str, str, str, str]] = []
        for part_url in resolved_part_urls:
            part_resp = await self._perform_get(part_url, platform_cfg)
            self._raise_for_http_access_error(part_resp, preview_url=None, secret_values=[])
            try:
                part_payload = part_resp.json()
            except ValueError as exc:
                raise SourceAccessError(
                    code="PROTOCOL_CHANGED",
                    message=f"平台分片目录 {sanitize_url(part_url)} 不是合法 JSON: {exc}",
                    fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
                ) from exc

            if isinstance(part_payload, list):
                items = part_payload
            elif isinstance(part_payload, dict):
                items = None
                for container_key in ("items", "data", "list", "resources"):
                    candidate = part_payload.get(container_key)
                    if isinstance(candidate, list):
                        items = candidate
                        break
                if items is None:
                    raise SourceAccessError(
                        code="PROTOCOL_CHANGED",
                        message=f"平台分片目录 {sanitize_url(part_url)} 结构不受支持。",
                        fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
                    )
            else:
                raise SourceAccessError(
                    code="PROTOCOL_CHANGED",
                    message=f"平台分片目录 {sanitize_url(part_url)} 根节点类型异常。",
                    fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
                )

            for raw_item in items:
                if not isinstance(raw_item, dict):
                    continue
                row_tuple = self._parse_catalog_entry(raw_item, platform_cfg.preview_url_template)
                if row_tuple is not None:
                    parsed_rows.append(row_tuple)

        self._db.run_migrations()
        with self._db.connect() as conn:
            for row_tuple in parsed_rows:
                conn.execute(
                    """
                    INSERT INTO platform_catalog_cache (
                        content_id, title, stage, grade, term, subject,
                        publisher_version, tag_paths_json, preview_url, download_meta_json, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(content_id) DO UPDATE SET
                        title = excluded.title,
                        stage = excluded.stage,
                        grade = excluded.grade,
                        term = excluded.term,
                        subject = excluded.subject,
                        publisher_version = excluded.publisher_version,
                        tag_paths_json = excluded.tag_paths_json,
                        preview_url = excluded.preview_url,
                        download_meta_json = excluded.download_meta_json,
                        synced_at = excluded.synced_at
                    """,
                    row_tuple,
                )

        return {
            "synced_count": len(parsed_rows),
            "part_count": len(resolved_part_urls),
        }

    def search_catalog(
        self,
        stage: str | None = None,
        grade: str | None = None,
        term: str | None = None,
        subject: str | None = None,
        keyword: str | None = None,
        district: str = "default",
        only_tianjin_matched: bool = False,
        only_latest_curriculum: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """在 SQLite 平台缓存中检索教材，结合 TianjinRegistry 匹配打分并置顶推荐版本。"""
        self._db.run_migrations()
        norm_stage = (stage or "").strip() or None
        norm_grade = normalize_grade(grade) or None
        norm_term = (term or "").strip() or None
        norm_subject = normalize_subject(subject) or None
        norm_keyword = (keyword or "").strip().lower() or None

        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM platform_catalog_cache").fetchall()

        tianjin_entries = self._tianjin_registry.list_versions(
            stage=norm_stage,
            subject=norm_subject,
            district=district,
        )

        matched_results: list[dict[str, Any]] = []
        for row in rows:
            row_stage = str(row["stage"] or "")
            row_grade = str(row["grade"] or "")
            row_term = str(row["term"] or "")
            row_subject = str(row["subject"] or "")
            row_title = str(row["title"] or "")
            row_pub = str(row["publisher_version"] or "")
            try:
                tag_paths = json.loads(row["tag_paths_json"] or "[]")
            except ValueError:
                tag_paths = []
            if not isinstance(tag_paths, list):
                tag_paths = []
            try:
                download_meta = json.loads(row["download_meta_json"] or "{}")
            except ValueError:
                download_meta = {}
            if not isinstance(download_meta, dict):
                download_meta = {}

            if norm_stage and row_stage != norm_stage:
                continue
            if norm_subject and normalize_subject(row_subject) != norm_subject:
                continue
            if norm_grade and normalize_grade(row_grade) != norm_grade:
                continue
            if norm_term and norm_term not in row_term and row_term != norm_term:
                continue
            if norm_keyword:
                haystack = " ".join(
                    [
                        str(row["content_id"]),
                        row_title,
                        row_stage,
                        row_grade,
                        row_term,
                        row_subject,
                        row_pub,
                        *[str(t) for t in tag_paths],
                    ]
                ).lower()
                if norm_keyword not in haystack:
                    continue

            record: dict[str, Any] = {
                "content_id": str(row["content_id"]),
                "title": row_title,
                "stage": row_stage,
                "grade": row_grade,
                "term": row_term,
                "subject": row_subject,
                "publisher_version": row_pub,
                "tag_paths": [str(t) for t in tag_paths],
                "preview_url": str(row["preview_url"] or ""),
                "download_meta": download_meta,
                "synced_at": str(row["synced_at"] or ""),
            }

            edition_badge, edition_priority, is_latest_curriculum = _detect_edition_info(
                row_title, [str(t) for t in tag_paths]
            )
            if only_latest_curriculum and not is_latest_curriculum:
                continue

            recommended, score, matched_label = _score_tianjin_match(record, tianjin_entries)
            if only_tianjin_matched and not recommended:
                continue

            record["tianjin_recommended"] = recommended
            record["match_score"] = score
            record["matched_tianjin_version"] = matched_label
            record["edition_badge"] = edition_badge
            record["is_latest_curriculum"] = is_latest_curriculum
            record["_edition_priority"] = edition_priority
            matched_results.append(record)

        matched_results.sort(
            key=lambda item: (
                0 if item["tianjin_recommended"] else 1,
                -int(item.get("_edition_priority", 0)),
                -int(item["match_score"]),
                item["title"],
                item["content_id"],
            )
        )
        for item in matched_results:
            item.pop("_edition_priority", None)
        if limit > 0:
            return matched_results[:limit]
        return matched_results

    async def _fetch_detail_metadata_and_pdf_url(
        self,
        *,
        content_id: str,
        platform_cfg: ZxxPlatformConfig,
        secrets_dict: dict[str, str],
        preview_url: str | None,
    ) -> tuple[str, dict[str, Any]]:
        """请求资源详情端点解析真实 PDF 下载地址及补充教材元数据。"""
        detail_url = _format_template(platform_cfg.detail_url_template, content_id)
        if not detail_url:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="未配置可用的详情接口或 PDF 下载地址模板，无法定位教材 PDF。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        auth_headers = build_zxx_auth_headers(detail_url, "GET", secrets_dict)
        secret_values = collect_zxx_secret_values(secrets_dict, auth_headers)
        detail_resp = await self._perform_get(
            detail_url,
            platform_cfg,
            headers=auth_headers,
            secret_values=secret_values,
            preview_url=preview_url,
        )
        self._raise_for_http_access_error(
            detail_resp,
            preview_url=preview_url,
            secret_values=secret_values,
        )
        if _looks_like_captcha_or_login_html(detail_resp):
            raise SourceAccessError(
                code="CAPTCHA_OR_FORBIDDEN",
                message="平台资源详情返回了网页登录或人机验证页面，无法自动化拉取。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        try:
            detail_payload = detail_resp.json()
        except ValueError as exc:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message=f"平台资源详情返回非 JSON 格式响应: {exc}",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            ) from exc

        if not isinstance(detail_payload, dict):
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="平台资源详情根节点不是有效的 JSON 对象。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        extracted_url = _extract_pdf_url_from_payload(detail_payload)
        if not extracted_url:
            raise SourceAccessError(
                code="PROTOCOL_CHANGED",
                message="平台资源详情中未包含可用的 PDF 下载地址（ti_items）。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        extra_meta: dict[str, Any] = {}
        extracted_title = _extract_title(detail_payload)
        if extracted_title:
            extra_meta["title"] = extracted_title
        return extracted_url, extra_meta

    async def download_textbook(
        self,
        content_id: str,
        metadata_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """使用用户配置的合规凭据拉取指定教材 PDF，严格校验并 SHA-256 去重入库。"""
        clean_id = (content_id or "").strip()
        if not clean_id:
            raise ValueError("content_id 不能为空")

        settings = self._config_loader.load()
        platform_cfg = settings.zxx_platform
        self._db.run_migrations()

        cached_meta: dict[str, Any] = {}
        cached_download_meta: dict[str, Any] = {}
        cached_preview = ""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM platform_catalog_cache WHERE content_id = ?",
                (clean_id,),
            ).fetchone()
        if row is not None:
            cached_meta = {
                "title": str(row["title"] or ""),
                "stage": str(row["stage"] or ""),
                "grade": str(row["grade"] or ""),
                "term": str(row["term"] or ""),
                "subject": str(row["subject"] or ""),
                "publisher_version": str(row["publisher_version"] or ""),
            }
            cached_preview = str(row["preview_url"] or "")
            try:
                parsed_meta = json.loads(row["download_meta_json"] or "{}")
                if isinstance(parsed_meta, dict):
                    cached_download_meta = parsed_meta
            except ValueError:
                cached_download_meta = {}

        override = metadata_override or {}
        merged_meta = {**cached_meta, **override}
        preview_url = (
            str(override.get("preview_url") or "").strip()
            or cached_preview
            or _format_template(platform_cfg.preview_url_template, clean_id)
            or None
        )

        # 1. 检查合规凭据是否已配置；缺失时立即抛出 AUTH_MISSING，绝不尝试无凭据强拉
        secrets_dict = self._collect_platform_secrets(platform_cfg)
        probe_url = (
            _format_template(platform_cfg.pdf_url_template, clean_id)
            or _format_template(platform_cfg.detail_url_template, clean_id)
            or preview_url
            or "https://placeholder.invalid/"
        )
        if not build_zxx_auth_headers(probe_url, "GET", secrets_dict):
            raise SourceAccessError(
                code="AUTH_MISSING",
                message="未配置国家中小学智慧教育平台登录凭据（Cookie / X-ND-AUTH 或 access_token + mac_key）。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        # 2. 确定目标 PDF 下载地址（先查元数据/缓存 -> 再试 pdf_url_template -> 404 或未配置时查 detail_url_template）
        direct_meta_pdf = (
            str(override.get("pdf_url") or "").strip()
            or _extract_pdf_url_from_payload(cached_download_meta)
        )
        template_pdf = _format_template(platform_cfg.pdf_url_template, clean_id)

        pdf_response: httpx.Response | None = None
        last_secret_values: list[str] = collect_zxx_secret_values(secrets_dict)

        if direct_meta_pdf:
            auth_headers = build_zxx_auth_headers(direct_meta_pdf, "GET", secrets_dict)
            last_secret_values = collect_zxx_secret_values(secrets_dict, auth_headers)
            pdf_response = await self._perform_get(
                direct_meta_pdf,
                platform_cfg,
                headers=auth_headers,
                secret_values=last_secret_values,
                preview_url=preview_url,
            )
        elif template_pdf:
            auth_headers = build_zxx_auth_headers(template_pdf, "GET", secrets_dict)
            last_secret_values = collect_zxx_secret_values(secrets_dict, auth_headers)
            candidate_resp = await self._perform_get(
                template_pdf,
                platform_cfg,
                headers=auth_headers,
                secret_values=last_secret_values,
                preview_url=preview_url,
            )
            if candidate_resp.status_code == 404 and platform_cfg.detail_url_template.strip():
                resolved_url, detail_meta = await self._fetch_detail_metadata_and_pdf_url(
                    content_id=clean_id,
                    platform_cfg=platform_cfg,
                    secrets_dict=secrets_dict,
                    preview_url=preview_url,
                )
                merged_meta = {**detail_meta, **merged_meta}
                auth_headers = build_zxx_auth_headers(resolved_url, "GET", secrets_dict)
                last_secret_values = collect_zxx_secret_values(secrets_dict, auth_headers)
                pdf_response = await self._perform_get(
                    resolved_url,
                    platform_cfg,
                    headers=auth_headers,
                    secret_values=last_secret_values,
                    preview_url=preview_url,
                )
            else:
                pdf_response = candidate_resp
        else:
            resolved_url, detail_meta = await self._fetch_detail_metadata_and_pdf_url(
                content_id=clean_id,
                platform_cfg=platform_cfg,
                secrets_dict=secrets_dict,
                preview_url=preview_url,
            )
            merged_meta = {**detail_meta, **merged_meta}
            auth_headers = build_zxx_auth_headers(resolved_url, "GET", secrets_dict)
            last_secret_values = collect_zxx_secret_values(secrets_dict, auth_headers)
            pdf_response = await self._perform_get(
                resolved_url,
                platform_cfg,
                headers=auth_headers,
                secret_values=last_secret_values,
                preview_url=preview_url,
            )

        assert pdf_response is not None
        self._raise_for_http_access_error(
            pdf_response,
            preview_url=preview_url,
            secret_values=last_secret_values,
        )

        # 3. 拦截伪装为 HTTP 200 的验证码/登录网页响应
        if _looks_like_captcha_or_login_html(pdf_response):
            logger.warning("平台 PDF 请求返回网页或人机验证拦截内容，已终止拉取。")
            raise SourceAccessError(
                code="CAPTCHA_OR_FORBIDDEN",
                message="平台返回了登录跳转或人机验证码页面而非 PDF 文件，请前往官方预览页手动下载。",
                preview_url=preview_url,
                fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            )

        # 4. 严格校验 PDF 魔数与 PyMuPDF 结构，SHA-256 去重落盘并写入 textbooks 表
        default_filename = f"{merged_meta.get('title') or clean_id}.pdf"
        return ingest_pdf_bytes(
            settings=settings,
            db=self._db,
            filename=default_filename,
            content=pdf_response.content,
            source_type="zxx",
            metadata=merged_meta,
            zxx_content_id=clean_id,
            preview_url=preview_url,
            fallback_hint=DEFAULT_LOCAL_FALLBACK_HINT,
            config_path=self._config_loader.config_path,
        )
