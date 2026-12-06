"""国家中小学智慧教育平台全国通用目录同步与合规 PDF 拉取客户端（零地域耦合）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.config import ConfigLoader, ZxxPlatformConfig
from app.core.database import DatabaseManager
from app.infra.zxx_auth import build_zxx_auth_headers, collect_zxx_secret_values

logger = logging.getLogger(__name__)

_STAGES = ("小学", "初中", "高中")
_SPECIAL_STAGE_MARKERS = ("特殊教育", "盲校", "聋校", "培智学校")
_GRADE_ORDER: tuple[str, ...] = (
    "一年级", "二年级", "三年级", "四年级", "五年级", "六年级",
    "七年级", "八年级", "九年级", "高一", "高二", "高三", "高中",
)
# 标题兜底匹配时优先匹配“高一年级/高一”等长词，避免被“一年级”误吞
_GRADES_FALLBACK = (
    "高一年级", "高二年级", "高三年级",
    "高一", "高二", "高三",
    "一年级", "二年级", "三年级", "四年级", "五年级", "六年级",
    "七年级", "八年级", "九年级",
)
_STARTING_GRADE_RE = re.compile(r"[（(]\s*[一三]年级起点\s*[）)]")
_TERMS = (
    "上册", "下册", "全一册", "必修上册", "必修下册",
    "必修第一册", "必修第二册", "必修第三册",
    "必修 第一册", "必修 第二册", "必修 第三册", "必修 全一册",
    "选择性必修第一册", "选择性必修第二册", "选择性必修第三册", "选择性必修第四册",
    "选择性必修 第一册", "选择性必修 第二册", "选择性必修 第三册", "选择性必修 第四册",
)
_SUBJECT_TAG_MAP: dict[str, str] = {
    "语文": "语文",
    "数学": "数学",
    "英语": "英语",
    "道德与法治": "道德与法治",
    "思想政治": "思想政治",
    "物理": "物理",
    "化学": "化学",
    "生物学": "生物学",
    "生物": "生物学",
    "历史": "历史",
    "地理": "地理",
    "地理图册": "地理",
    "科学": "科学",
    "信息技术": "信息技术",
    "信息科技": "信息技术",
    "通用技术": "通用技术",
    "体育与健康": "体育与健康",
    "艺术·音乐": "音乐",
    "音乐": "音乐",
    "艺术·美术": "美术",
    "美术": "美术",
    "语文·书法练习指导": "书法",
    "书法": "书法",
    "日语": "日语",
    "俄语": "俄语",
    "法语": "法语",
    "德语": "德语",
    "西班牙语": "西班牙语",
    "生活语文": "生活语文",
    "生活数学": "生活数学",
    "生活适应": "生活适应",
    "沟通与交往": "沟通与交往",
    "律动": "律动",
}
_SUBJECT_ORDER: tuple[str, ...] = (
    "语文", "数学", "英语", "道德与法治", "科学",
    "物理", "化学", "生物学", "历史", "地理", "思想政治",
    "信息技术", "通用技术", "体育与健康", "音乐", "美术", "书法",
    "日语", "俄语", "法语", "德语", "西班牙语",
)
_SUBJECTS_FALLBACK = (
    "道德与法治", "思想政治", "体育与健康", "通用技术", "信息技术", "信息科技",
    "生活语文", "生活数学", "生活适应", "生物学", "语文", "数学", "英语",
    "物理", "化学", "生物", "历史", "地理", "科学", "音乐", "美术", "书法",
    "日语", "俄语", "法语", "德语", "西班牙语",
)
# 主流教材版本优先排序（便于前端版本下拉与快捷标签置顶展示）
_POPULAR_PUBLISHERS: tuple[str, ...] = (
    "人教版", "统编版", "苏教版", "北师大版", "沪教版", "外研社版", "译林版",
    "北京版", "青岛版", "冀教版", "教科版", "鲁教版", "浙教版", "粤教版",
    "湘教版", "华东师大版", "西南大学版", "苏科版", "沪科技版", "鲁科版",
    "人教A版", "人教B版", "人教PEP版", "人教精通版", "人教鄂教版",
    "鄂教版", "川教版", "闽教版", "陕旅版", "大象社版", "科普版", "华中师大版",
)
_PUBLISHERS_FALLBACK = _POPULAR_PUBLISHERS + ("部编版", "外研版", "西师大版", "人音版", "人美版", "苏少版", "中图版")
_PUBLISHER_PAREN_STRIP_RE = re.compile(r"[（(]\s*(?:主编[：:][^）)]*|五线谱|简谱)\s*[）)]")
_PUBLISHER_YEAR_RE = re.compile(r"^\d{4}年版$")
_PUBLISHER_ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "人教": ("人教", "人民教育"),
    "人教版": ("人教版",),
    "苏教": ("苏教", "苏科", "苏少"),
    "苏教版": ("苏教版",),
    "北师": ("北师大",),
    "北师大": ("北师大",),
    "外研": ("外研",),
    "外研版": ("外研社版", "外研版"),
    "部编": ("统编版", "部编版"),
    "部编版": ("统编版", "部编版"),
    "西师": ("西南大学版", "西师"),
    "西师版": ("西南大学版", "西师"),
    "西师大版": ("西南大学版", "西师"),
    "华师": ("华东师大", "华中师大"),
    "华师大": ("华东师大", "华中师大"),
    "译林": ("译林",),
    "沪教": ("沪教", "沪科技", "沪科教", "沪外教"),
    "青岛": ("青岛版",),
    "冀教": ("冀教",),
    "鲁教": ("鲁教",),
    "浙教": ("浙教",),
    "粤教": ("粤教",),
    "湘教": ("湘教",),
    "北京": ("北京版",),
}
_STAGE_LABELS: dict[str, str] = {
    "primary": "小学",
    "junior": "初中",
    "senior": "高中",
    "special": "特殊教育",
}
_CAPTCHA_MARKERS = ("<html", "<!doctype html", "captcha", "验证码", "人机验证", "统一身份认证")


class ZxxClientError(RuntimeError):
    def __init__(self, code: str, message: str, *, preview_url: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.preview_url = preview_url


def _is_loopback(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
        return host in {"127.0.0.1", "localhost", "::1"}
    except Exception:
        return False


def _extract_tags(item: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for key in ("tag_paths", "tag_list"):
        raw = item.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    tags.append(entry.strip())
                elif isinstance(entry, dict):
                    name = entry.get("tag_name") or entry.get("name")
                    if isinstance(name, str) and name.strip():
                        tags.append(name.strip())
    return tags


def _match_first(text: str, candidates: tuple[str, ...]) -> str:
    for c in candidates:
        if c in text:
            return c
    return ""


def _normalize_publisher_tag(raw: str) -> str:
    """将平台版本标签规范为清晰易筛选的教材版本名（保留人教A/B版等差异，去除主编/谱式后缀）。"""
    val = (raw or "").strip()
    if not val or _PUBLISHER_YEAR_RE.match(val):
        return ""
    if "人教版" in val and ("B版" in val or "Ｂ版" in val):
        return "人教B版"
    if "人教版" in val and ("A版" in val or "Ａ版" in val):
        return "人教A版"
    # 连续剥离“（主编：...）”“（五线谱）”“（简谱）”等附加括号
    cleaned = _PUBLISHER_PAREN_STRIP_RE.sub("", val).strip()
    if cleaned.startswith("配套") and len(cleaned) > 3:
        cleaned = cleaned[2:].strip()
    if cleaned == "外研版":
        return "外研社版"
    if cleaned == "部编版":
        return "统编版"
    return cleaned


def _parse_catalog_metadata(title: str, tags: list[str]) -> dict[str, str]:
    """优先依据平台精确 tag_list 字段解析学段、年级、册次、学科与教材版本，彻底避免子串误判。"""
    clean_tags = [t.strip() for t in tags if isinstance(t, str) and t.strip() and "/" not in t]
    tag_set = set(clean_tags)
    title_str = (title or "").strip()

    # 1. 学段（特殊教育单独归类，避免混入常规小学/初中列表）
    stage = ""
    if any(m in tag_set for m in _SPECIAL_STAGE_MARKERS) or any(m in title_str for m in ("盲校", "聋校", "培智学校")):
        stage = "special"
    else:
        for t in clean_tags:
            if t.startswith("小学"):
                stage = "primary"
                break
            if t.startswith("初中"):
                stage = "junior"
                break
            if t.startswith("高中"):
                stage = "senior"
                break
        if not stage:
            stage_cn = _match_first(title_str, _STAGES)
            if stage_cn == "小学":
                stage = "primary"
            elif stage_cn == "初中":
                stage = "junior"
            elif stage_cn == "高中":
                stage = "senior"

    # 2. 年级（精确匹配 tag 优先，防止“高一年级”或“（一年级起点）六年级”被误判为“一年级”）
    grade = ""
    exact_grade_map = {
        "一年级": "一年级", "二年级": "二年级", "三年级": "三年级",
        "四年级": "四年级", "五年级": "五年级", "六年级": "六年级",
        "七年级": "七年级", "八年级": "八年级", "九年级": "九年级",
        "高一年级": "高一", "高二年级": "高二", "高三年级": "高三",
        "高一": "高一", "高二": "高二", "高三": "高三",
    }
    for t in clean_tags:
        if t in exact_grade_map:
            grade = exact_grade_map[t]
            break
    if not grade:
        title_no_origin = _STARTING_GRADE_RE.sub("", title_str)
        matched_g = _match_first(title_no_origin, _GRADES_FALLBACK)
        if matched_g:
            grade = exact_grade_map.get(matched_g, matched_g)
        elif "高中年级" in tag_set or stage == "senior":
            grade = "高中"

    # 根据年级回补缺失学段（非特教）
    if not stage and grade:
        if grade in ("一年级", "二年级", "三年级", "四年级", "五年级", "六年级"):
            stage = "primary"
        elif grade in ("七年级", "八年级", "九年级"):
            stage = "junior"
        elif grade in ("高一", "高二", "高三", "高中"):
            stage = "senior"

    # 3. 册次
    term = ""
    for t in clean_tags:
        if t in ("上册", "下册", "全一册") or t.startswith(("必修", "选择性必修")):
            term = t.replace(" ", "")
            break
    if not term:
        term = _match_first(title_str, _TERMS).replace(" ", "")

    # 4. 学科
    subject = ""
    for t in clean_tags:
        if t in _SUBJECT_TAG_MAP:
            subject = _SUBJECT_TAG_MAP[t]
            break
    if not subject:
        matched_s = _match_first(title_str, _SUBJECTS_FALLBACK)
        if matched_s:
            subject = _SUBJECT_TAG_MAP.get(matched_s, matched_s)

    # 5. 教材版本（自动识别平台所有含“版”字标签，覆盖人教/苏教/北师大/北京/华东师大/西南大学/外研社/译林等全部版本）
    publisher = ""
    for t in clean_tags:
        if "版" in t and not _PUBLISHER_YEAR_RE.match(t):
            norm = _normalize_publisher_tag(t)
            if norm:
                publisher = norm
                break
    if not publisher:
        title_no_rev = re.sub(r"（根据\d{4}年版[^）]*）", "", title_str)
        matched_p = _match_first(title_no_rev, _PUBLISHERS_FALLBACK)
        if matched_p:
            publisher = _normalize_publisher_tag(matched_p)

    return {
        "stage": stage,
        "grade": grade,
        "term": term,
        "subject": subject,
        "publisher": publisher,
    }


def _extract_pdf_urls(payload: Any) -> list[str]:
    """从智慧教育平台详情 JSON 中提取所有有效的 PDF 下载候选 URL（严禁误选 ebook_mapping.txt 等非 PDF 文件）。"""
    if not isinstance(payload, dict):
        return []
    ti_items = payload.get("ti_items") or []
    if not isinstance(ti_items, list):
        return []

    def _valid_http_urls(item: dict[str, Any]) -> list[str]:
        storages = item.get("ti_storages") or []
        if not isinstance(storages, list):
            return []
        return [
            u.strip()
            for u in storages
            if isinstance(u, str) and u.strip().lower().startswith(("http://", "https://"))
        ]

    preferred: list[str] = []
    secondary: list[str] = []

    for item in ti_items:
        if not isinstance(item, dict):
            continue
        flag = str(item.get("ti_file_flag") or "").strip().lower()
        fmt = str(item.get("ti_format") or "").strip().lower()
        urls = _valid_http_urls(item)
        if not urls:
            continue

        # 明确排除非 PDF 附件（目录映射 txt、热区 txt、缩略图 jpg、切图目录 folder）
        if flag in ("ebook_mapping", "hot_zone", "thumbnail", "thumbnail_1", "image", "cover"):
            continue
        if fmt in ("txt", "jpg", "jpeg", "png", "webp", "folder", "json", "xml", "html"):
            continue

        pdf_suffix_urls = [u for u in urls if u.lower().split("?", 1)[0].endswith(".pdf")]
        if pdf_suffix_urls:
            if flag in ("pdf", "source") or fmt == "pdf":
                preferred.extend(pdf_suffix_urls)
            else:
                secondary.extend(pdf_suffix_urls)
        elif fmt == "pdf" or flag == "pdf":
            secondary.extend(urls)

    ordered: list[str] = []
    seen: set[str] = set()
    for u in preferred + secondary:
        if u not in seen:
            seen.add(u)
            ordered.append(u)
    return ordered


def _extract_pdf_url(payload: Any) -> str:
    urls = _extract_pdf_urls(payload)
    return urls[0] if urls else ""


def _extract_pdf_version_meta(payload: Any) -> dict[str, Any]:
    """从智慧教育平台教材详情 JSON 中提取 PDF 文件 MD5、大小与更新时间指纹（用于精准检测新版教材，零误判）。"""
    if not isinstance(payload, dict):
        return {"ti_md5": "", "ti_size": 0, "update_time": "", "version_fingerprint": "", "title": ""}
    raw_t = payload.get("title")
    if isinstance(raw_t, dict):
        title = str(raw_t.get("zh-CN") or next(iter(raw_t.values()), "")).strip()
    else:
        title = str(raw_t or (payload.get("global_title") or {}).get("zh-CN") or "").strip()
    update_time = str(payload.get("update_time") or "").strip()
    custom_size = int((payload.get("custom_properties") or {}).get("size") or 0)

    ti_md5 = ""
    ti_size = custom_size
    ti_items = payload.get("ti_items") or []
    if isinstance(ti_items, list):
        for item in ti_items:
            if not isinstance(item, dict):
                continue
            fmt = str(item.get("ti_format") or "").strip().lower()
            flag = str(item.get("ti_file_flag") or "").strip().lower()
            if flag in ("ebook_mapping", "hot_zone", "thumbnail", "thumbnail_1", "image", "cover"):
                continue
            storages = item.get("ti_storages") or []
            has_pdf_url = any(
                isinstance(u, str) and u.strip().lower().split("?", 1)[0].endswith(".pdf") for u in storages
            )
            if fmt == "pdf" or flag == "pdf" or has_pdf_url:
                cand_md5 = str(item.get("ti_md5") or "").strip().lower()
                cand_size = int(item.get("ti_size") or 0)
                if cand_md5:
                    ti_md5 = cand_md5
                if cand_size > 0:
                    ti_size = cand_size
                if flag in ("pdf", "source") or fmt == "pdf":
                    break

    fingerprint = f"{ti_md5}|{ti_size}|{update_time}" if (ti_md5 or ti_size or update_time) else ""
    return {
        "ti_md5": ti_md5,
        "ti_size": ti_size,
        "update_time": update_time,
        "version_fingerprint": fingerprint,
        "title": title,
    }


class ZxxCatalogClient:
    """国家中小学智慧教育平台目录同步、全国多维检索与合规凭据 PDF 下载。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db
        self._catalog_normalized = False

    async def _get(
        self,
        url: str,
        cfg: ZxxPlatformConfig,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> httpx.Response:
        req_headers = {"User-Agent": cfg.user_agent}
        if headers:
            req_headers.update(headers)
        kwargs: dict[str, Any] = {
            "follow_redirects": True,
            "timeout": timeout if timeout is not None else cfg.timeout_seconds,
        }
        if _is_loopback(url):
            kwargs["trust_env"] = False
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                return await client.get(url, headers=req_headers)
        except (httpx.TimeoutException, httpx.TransportError, ssl.SSLError, OSError) as exc:
            raise ZxxClientError("NETWORK_ERROR", f"请求智慧教育平台失败或连接中断: {exc}") from exc

    async def _download_binary_stream(
        self,
        url: str,
        cfg: ZxxPlatformConfig,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> tuple[int, bytes]:
        """流式下载大体积教材 PDF（兼容 200MB+ 文件并完整捕获 TLS/SSL 分片错误，供多存储节点自动切换重试）。"""
        req_headers = {"User-Agent": cfg.user_agent}
        if headers:
            req_headers.update(headers)
        kwargs: dict[str, Any] = {
            "follow_redirects": True,
            "timeout": timeout if timeout is not None else cfg.timeout_seconds,
        }
        if _is_loopback(url):
            kwargs["trust_env"] = False
        try:
            async with httpx.AsyncClient(**kwargs) as client:
                async with client.stream("GET", url, headers=req_headers) as resp:
                    status = resp.status_code
                    if status != 200:
                        return status, b""
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes(chunk_size=131072):
                        buf.extend(chunk)
                    return status, bytes(buf)
        except (httpx.TimeoutException, httpx.TransportError, ssl.SSLError, OSError) as exc:
            raise ZxxClientError("NETWORK_ERROR", f"下载教材 PDF 连接中断或 SSL 抖动: {exc}") from exc

    def _ensure_catalog_normalized(self) -> None:
        """若本地已有旧版同步缓存（大量 publisher 为空或高一/特教未分离），自动一次性清洗回填元数据。"""
        if self._catalog_normalized:
            return
        self._db.run_migrations()
        with self._db.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM platform_catalog_cache").fetchone()[0]
            if total == 0:
                self._catalog_normalized = True
                return
            # 检查是否存在尚未规范化的旧记录（如存在含“版”标签但 publisher 为空，或存在特殊教育仍标为 primary/空）
            need_fix = conn.execute(
                """
                SELECT 1 FROM platform_catalog_cache
                WHERE (publisher = '' AND tag_paths_json LIKE '%版%')
                   OR (stage != 'special' AND tag_paths_json LIKE '%特殊教育%')
                   OR (grade = '一年级' AND (tag_paths_json LIKE '%高一年级%' OR title LIKE '%一年级起点%'))
                LIMIT 1
                """
            ).fetchone()
            if not need_fix:
                self._catalog_normalized = True
                return

            rows = conn.execute(
                "SELECT content_id, title, stage, grade, term, subject, publisher, tag_paths_json FROM platform_catalog_cache"
            ).fetchall()
            updates: list[tuple[str, str, str, str, str, str]] = []
            for r in rows:
                try:
                    tags = json.loads(r["tag_paths_json"] or "[]")
                    if not isinstance(tags, list):
                        tags = []
                except Exception:
                    tags = []
                parsed = _parse_catalog_metadata(r["title"], tags)
                if (
                    parsed["stage"] != r["stage"]
                    or parsed["grade"] != r["grade"]
                    or parsed["term"] != r["term"]
                    or parsed["subject"] != r["subject"]
                    or parsed["publisher"] != r["publisher"]
                ):
                    updates.append((
                        parsed["stage"],
                        parsed["grade"],
                        parsed["term"],
                        parsed["subject"],
                        parsed["publisher"],
                        r["content_id"],
                    ))
            if updates:
                conn.executemany(
                    """
                    UPDATE platform_catalog_cache
                    SET stage = ?, grade = ?, term = ?, subject = ?, publisher = ?
                    WHERE content_id = ?
                    """,
                    updates,
                )
        self._catalog_normalized = True

    async def sync_catalog(self) -> dict[str, int]:
        cfg = self._config_loader.load().zxx_platform
        if not cfg.version_url.strip():
            raise ZxxClientError("CONFIG_ERROR", "未配置 zxx_platform.version_url")

        ver_resp = await self._get(cfg.version_url, cfg)
        if ver_resp.status_code != 200:
            raise ZxxClientError("HTTP_ERROR", f"拉取目录索引失败（HTTP {ver_resp.status_code}）")
        ver_json = ver_resp.json()
        raw_urls = ver_json.get("urls") if isinstance(ver_json, dict) else None
        if isinstance(raw_urls, str):
            parts = [u.strip() for u in raw_urls.split(",") if u.strip()]
        elif isinstance(raw_urls, list):
            parts = [str(u).strip() for u in raw_urls if str(u).strip()]
        else:
            parts = []
        if not parts:
            raise ZxxClientError("PROTOCOL_CHANGED", "目录索引未返回分片 URL 列表")

        rows: list[tuple[Any, ...]] = []
        for entry in parts:
            if entry.startswith(("http://", "https://")):
                part_url = entry
            else:
                base = cfg.catalog_base_url.rstrip("/") + "/"
                part_url = urljoin(base, entry.lstrip("/"))
            p_resp = await self._get(part_url, cfg)
            if p_resp.status_code != 200:
                continue
            payload = p_resp.json()
            items = payload if isinstance(payload, list) else (
                payload.get("items") or payload.get("data") or payload.get("list") or []
                if isinstance(payload, dict) else []
            )
            for item in items:
                if not isinstance(item, dict):
                    continue
                cid = str(item.get("id") or item.get("content_id") or "").strip()
                raw_title = item.get("title")
                if isinstance(raw_title, dict):
                    title = str(raw_title.get("zh-CN") or next(iter(raw_title.values()), "")).strip()
                else:
                    title = str(raw_title or (item.get("global_title") or {}).get("zh-CN") or "").strip()
                if not cid or not title:
                    continue
                tags = _extract_tags(item)
                parsed = _parse_catalog_metadata(title, tags)
                preview_url = cfg.preview_url_template.replace("{content_id}", cid) if cfg.preview_url_template else ""
                dl_meta = {
                    "pdf_url": _extract_pdf_url(item),
                    "update_time": str(item.get("update_time") or "").strip(),
                    "size": int((item.get("custom_properties") or {}).get("size") or 0),
                }
                rows.append((
                    cid,
                    title,
                    parsed["stage"],
                    parsed["grade"],
                    parsed["term"],
                    parsed["subject"],
                    parsed["publisher"],
                    json.dumps(tags, ensure_ascii=False),
                    preview_url,
                    json.dumps(dl_meta, ensure_ascii=False),
                ))

        self._db.run_migrations()
        with self._db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO platform_catalog_cache (
                    content_id, title, stage, grade, term, subject,
                    publisher, tag_paths_json, preview_url, download_meta_json, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(content_id) DO UPDATE SET
                    title = excluded.title,
                    stage = excluded.stage,
                    grade = excluded.grade,
                    term = excluded.term,
                    subject = excluded.subject,
                    publisher = excluded.publisher,
                    tag_paths_json = excluded.tag_paths_json,
                    preview_url = excluded.preview_url,
                    download_meta_json = excluded.download_meta_json,
                    synced_at = datetime('now')
                """,
                rows,
            )
        self._catalog_normalized = True
        return {"synced_count": len(rows), "part_count": len(parts)}

    def _build_filter_where(
        self,
        *,
        stage: str | None = None,
        grade: str | None = None,
        subject: str | None = None,
        publisher: str | None = None,
        term: str | None = None,
        keyword: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if stage and stage.strip():
            clauses.append("stage = ?")
            params.append(stage.strip())
        if grade and grade.strip():
            clauses.append("grade = ?")
            params.append(grade.strip())
        if subject and subject.strip():
            clauses.append("subject = ?")
            params.append(subject.strip())
        if publisher and publisher.strip():
            pub = publisher.strip()
            aliases = _PUBLISHER_ALIAS_MAP.get(pub)
            if aliases and len(aliases) > 1:
                sub_or = " OR ".join("publisher LIKE ?" for _ in aliases)
                clauses.append(f"({sub_or})")
                params.extend(f"%{a}%" for a in aliases)
            elif pub.endswith("版"):
                clauses.append("publisher = ?")
                params.append(_normalize_publisher_tag(pub) or pub)
            else:
                clauses.append("publisher LIKE ?")
                params.append(f"%{pub}%")
        if term and term.strip():
            clauses.append("term LIKE ?")
            params.append(f"%{term.strip()}%")
        if keyword and keyword.strip():
            tokens = [t.strip() for t in re.split(r"[\s,，、/+]+", keyword.strip()) if t.strip()]
            for tok in tokens:
                aliases = _PUBLISHER_ALIAS_MAP.get(tok)
                candidates = aliases if aliases else (tok,)
                or_parts: list[str] = []
                for cand in candidates:
                    like = f"%{cand}%"
                    or_parts.append(
                        "(title LIKE ? OR publisher LIKE ? OR grade LIKE ? OR subject LIKE ? OR term LIKE ? OR tag_paths_json LIKE ?)"
                    )
                    params.extend([like, like, like, like, like, like])
                clauses.append(f"({' OR '.join(or_parts)})")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def get_catalog_filters(
        self,
        *,
        stage: str | None = None,
        grade: str | None = None,
        subject: str | None = None,
        publisher: str | None = None,
    ) -> dict[str, Any]:
        """返回分面筛选选项（学段、年级、学科、教材版本、册次）与对应教材数量，动态联动。"""
        self._ensure_catalog_normalized()
        with self._db.connect() as conn:
            total_cached = conn.execute("SELECT COUNT(*) FROM platform_catalog_cache").fetchone()[0]

            stage_rows = conn.execute(
                "SELECT stage, COUNT(*) AS cnt FROM platform_catalog_cache WHERE stage != '' GROUP BY stage"
            ).fetchall()
            stage_map = {r["stage"]: r["cnt"] for r in stage_rows}
            stages = [
                {"value": code, "label": _STAGE_LABELS[code], "count": stage_map[code]}
                for code in ("primary", "junior", "senior", "special")
                if stage_map.get(code, 0) > 0
            ]

            g_where, g_params = self._build_filter_where(stage=stage)
            g_clause = f"{g_where} AND grade != ''" if g_where else "WHERE grade != ''"
            grade_rows = conn.execute(
                f"SELECT grade, COUNT(*) AS cnt FROM platform_catalog_cache {g_clause} GROUP BY grade",
                g_params,
            ).fetchall()
            grade_rank = {g: idx for idx, g in enumerate(_GRADE_ORDER)}
            grades = sorted(
                [{"value": r["grade"], "label": r["grade"], "count": r["cnt"]} for r in grade_rows],
                key=lambda x: (grade_rank.get(x["value"], 999), -x["count"], x["value"]),
            )

            s_where, s_params = self._build_filter_where(stage=stage, grade=grade)
            s_clause = f"{s_where} AND subject != ''" if s_where else "WHERE subject != ''"
            subj_rows = conn.execute(
                f"SELECT subject, COUNT(*) AS cnt FROM platform_catalog_cache {s_clause} GROUP BY subject",
                s_params,
            ).fetchall()
            subj_rank = {s: idx for idx, s in enumerate(_SUBJECT_ORDER)}
            subjects = sorted(
                [{"value": r["subject"], "label": r["subject"], "count": r["cnt"]} for r in subj_rows],
                key=lambda x: (subj_rank.get(x["value"], 999), -x["count"], x["value"]),
            )

            p_where, p_params = self._build_filter_where(stage=stage, grade=grade, subject=subject)
            p_clause = f"{p_where} AND publisher != ''" if p_where else "WHERE publisher != ''"
            pub_rows = conn.execute(
                f"SELECT publisher, COUNT(*) AS cnt FROM platform_catalog_cache {p_clause} GROUP BY publisher",
                p_params,
            ).fetchall()
            pub_rank = {p: idx for idx, p in enumerate(_POPULAR_PUBLISHERS)}
            publishers = sorted(
                [{"value": r["publisher"], "label": r["publisher"], "count": r["cnt"]} for r in pub_rows],
                key=lambda x: (pub_rank.get(x["value"], 999), -x["count"], x["value"]),
            )

            t_where, t_params = self._build_filter_where(stage=stage, grade=grade, subject=subject, publisher=publisher)
            t_clause = f"{t_where} AND term != ''" if t_where else "WHERE term != ''"
            term_rows = conn.execute(
                f"SELECT term, COUNT(*) AS cnt FROM platform_catalog_cache {t_clause} GROUP BY term",
                t_params,
            ).fetchall()
            term_order = {"上册": 0, "下册": 1, "全一册": 2}
            terms = sorted(
                [{"value": r["term"], "label": r["term"], "count": r["cnt"]} for r in term_rows],
                key=lambda x: (term_order.get(x["value"], 99), -x["count"], x["value"]),
            )

        return {
            "total_cached": total_cached,
            "stages": stages,
            "grades": grades,
            "subjects": subjects,
            "publishers": publishers,
            "terms": terms,
        }

    def search_catalog_with_total(
        self,
        *,
        stage: str | None = None,
        grade: str | None = None,
        subject: str | None = None,
        publisher: str | None = None,
        term: str | None = None,
        keyword: str | None = None,
        limit: int = 120,
        offset: int = 0,
    ) -> dict[str, Any]:
        """支持学段/年级/学科/版本/册次/多词关键词检索，常规主科教材与主流版本优先排序，返回总数与分页。"""
        self._ensure_catalog_normalized()
        where_sql, params = self._build_filter_where(
            stage=stage,
            grade=grade,
            subject=subject,
            publisher=publisher,
            term=term,
            keyword=keyword,
        )
        safe_limit = min(max(1, int(limit)), 500)
        safe_offset = max(0, int(offset))

        # 智能排序：普通教材优先于教师用书与特殊教育，核心学科优先，主流版本优先，同组内按上册->下册排序
        order_sql = """
            CASE WHEN stage = 'special' THEN 2
                 WHEN tag_paths_json LIKE '%教师用书%' THEN 1
                 ELSE 0 END ASC,
            CASE subject
                 WHEN '语文' THEN 1
                 WHEN '数学' THEN 2
                 WHEN '英语' THEN 3
                 WHEN '道德与法治' THEN 4
                 WHEN '科学' THEN 5
                 WHEN '物理' THEN 6
                 WHEN '化学' THEN 7
                 WHEN '生物学' THEN 8
                 WHEN '历史' THEN 9
                 WHEN '地理' THEN 10
                 WHEN '思想政治' THEN 11
                 WHEN '信息技术' THEN 12
                 WHEN '' THEN 99
                 ELSE 30 END ASC,
            CASE publisher
                 WHEN '人教版' THEN 1
                 WHEN '统编版' THEN 2
                 WHEN '苏教版' THEN 3
                 WHEN '北师大版' THEN 4
                 WHEN '沪教版' THEN 5
                 WHEN '外研社版' THEN 6
                 WHEN '译林版' THEN 7
                 WHEN '北京版' THEN 8
                 WHEN '青岛版' THEN 9
                 WHEN '冀教版' THEN 10
                 WHEN '教科版' THEN 11
                 WHEN '鲁教版' THEN 12
                 WHEN '浙教版' THEN 13
                 WHEN '粤教版' THEN 14
                 WHEN '湘教版' THEN 15
                 WHEN '华东师大版' THEN 16
                 WHEN '西南大学版' THEN 17
                 WHEN '苏科版' THEN 18
                 WHEN '' THEN 99
                 ELSE 30 END ASC,
            CASE grade
                 WHEN '一年级' THEN 1 WHEN '二年级' THEN 2 WHEN '三年级' THEN 3
                 WHEN '四年级' THEN 4 WHEN '五年级' THEN 5 WHEN '六年级' THEN 6
                 WHEN '七年级' THEN 7 WHEN '八年级' THEN 8 WHEN '九年级' THEN 9
                 WHEN '高一' THEN 10 WHEN '高二' THEN 11 WHEN '高三' THEN 12
                 WHEN '高中' THEN 13 ELSE 99 END ASC,
            CASE term WHEN '上册' THEN 1 WHEN '下册' THEN 2 WHEN '全一册' THEN 3 ELSE 9 END ASC,
            CASE WHEN title LIKE '%2025%' OR title LIKE '%2024%' THEN 0
                 WHEN title LIKE '%2022年版课程标准修订%' OR title LIKE '%新课标%' OR title LIKE '%修订%' THEN 1
                 WHEN title LIKE '%2019%' OR title LIKE '%2017%' THEN 2
                 ELSE 3 END ASC,
            title ASC
        """

        with self._db.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM platform_catalog_cache {where_sql}",
                params,
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM platform_catalog_cache {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, safe_limit, safe_offset],
            ).fetchall()

        return {
            "items": [dict(r) for r in rows],
            "total": int(total),
            "limit": safe_limit,
            "offset": safe_offset,
        }

    def search_catalog(
        self,
        *,
        stage: str | None = None,
        grade: str | None = None,
        subject: str | None = None,
        publisher: str | None = None,
        term: str | None = None,
        keyword: str | None = None,
        limit: int = 120,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.search_catalog_with_total(
            stage=stage,
            grade=grade,
            subject=subject,
            publisher=publisher,
            term=term,
            keyword=keyword,
            limit=limit,
            offset=offset,
        )["items"]

    async def fetch_remote_version_info(self, content_id: str) -> dict[str, Any] | None:
        """轻量拉取智慧教育平台教材详情 JSON（约 14KB），返回远程 PDF 的 MD5/大小/更新时间指纹。"""
        clean_id = (content_id or "").strip()
        if not clean_id:
            return None
        cfg = self._config_loader.load().zxx_platform
        if not cfg.detail_url_template:
            return None
        secrets = self._config_loader.secrets_store.load()
        for f in ("cookie", "x_nd_auth", "access_token", "mac_key"):
            val = getattr(cfg, f, "")
            if val:
                secrets[f"zxx_platform.{f}"] = val
        detail_url = cfg.detail_url_template.replace("{content_id}", clean_id)
        headers = build_zxx_auth_headers(detail_url, "GET", secrets) or None
        try:
            resp = await self._get(detail_url, cfg, headers=headers, timeout=20.0)
        except ZxxClientError as exc:
            logger.warning("拉取教材远程版本指纹失败 %s: %s", clean_id, exc)
            return None
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json()
        except Exception:
            return None
        info = _extract_pdf_version_meta(payload)
        info["content_id"] = clean_id
        return info

    async def download_pdf_bytes(self, content_id: str) -> tuple[bytes, dict[str, Any]]:
        clean_id = content_id.strip()
        if not clean_id:
            raise ZxxClientError("INVALID_INPUT", "content_id 不能为空")

        cfg = self._config_loader.load().zxx_platform
        secrets = self._config_loader.secrets_store.load()
        for f in ("cookie", "x_nd_auth", "access_token", "mac_key"):
            val = getattr(cfg, f, "")
            if val:
                secrets[f"zxx_platform.{f}"] = val

        self._ensure_catalog_normalized()
        meta: dict[str, Any] = {}
        candidate_urls: list[str] = []
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM platform_catalog_cache WHERE content_id = ?", (clean_id,)).fetchone()
        if row:
            meta = dict(row)
            try:
                dl_meta = json.loads(row["download_meta_json"] or "{}")
                cached_url = str(dl_meta.get("pdf_url") or "").strip()
                if cached_url and cached_url.lower().split("?", 1)[0].endswith(".pdf"):
                    candidate_urls.append(cached_url)
            except Exception:
                pass

        preview_url = meta.get("preview_url") or (
            cfg.preview_url_template.replace("{content_id}", clean_id) if cfg.preview_url_template else None
        )
        probe_url = (candidate_urls[0] if candidate_urls else "") or cfg.detail_url_template.replace("{content_id}", clean_id)
        if not build_zxx_auth_headers(probe_url, "GET", secrets):
            raise ZxxClientError(
                "AUTH_MISSING",
                "尚未登录国家智慧教育平台，请先点击「一键登录智慧教育平台」或配置凭据，或改用本地 PDF 上传。",
                preview_url=preview_url,
            )

        if not candidate_urls and cfg.detail_url_template:
            detail_url = cfg.detail_url_template.replace("{content_id}", clean_id)
            headers = build_zxx_auth_headers(detail_url, "GET", secrets)
            d_resp = await self._get(detail_url, cfg, headers=headers)
            if d_resp.status_code in (401, 403):
                raise ZxxClientError("AUTH_EXPIRED", "平台登录凭据已失效，请重新一键登录。", preview_url=preview_url)
            if d_resp.status_code != 200:
                raise ZxxClientError("HTTP_ERROR", f"获取教材详情失败（HTTP {d_resp.status_code}）", preview_url=preview_url)
            detail_json = d_resp.json()
            candidate_urls = _extract_pdf_urls(detail_json)
            if isinstance(detail_json, dict):
                ver_info = _extract_pdf_version_meta(detail_json)
                if ver_info.get("version_fingerprint"):
                    meta["remote_version"] = ver_info["version_fingerprint"]
                if not meta.get("title"):
                    raw_t = detail_json.get("title")
                    if isinstance(raw_t, dict):
                        meta["title"] = str(raw_t.get("zh-CN") or clean_id)
                    else:
                        meta["title"] = str(raw_t or clean_id)
                if not meta.get("publisher") or not meta.get("grade") or not meta.get("subject"):
                    detail_tags = _extract_tags(detail_json)
                    parsed = _parse_catalog_metadata(str(meta.get("title") or ""), detail_tags)
                    for k, v in parsed.items():
                        if v and not meta.get(k):
                            meta[k] = v

        if not candidate_urls:
            raise ZxxClientError(
                "PROTOCOL_CHANGED",
                "未能从平台详情解析出 PDF 下载链接，建议浏览器打开预览页下载后本地导入。",
                preview_url=preview_url,
            )

        # 教材 PDF 可达 200MB+（如带听力材料的外研社英语），采用流式读取 + r1/r2/r3 多节点跨轮次重试抗 SSL/网络抖动
        pdf_timeout = httpx.Timeout(
            connect=20.0,
            read=max(float(cfg.timeout_seconds), 300.0),
            write=30.0,
            pool=30.0,
        )
        last_error: ZxxClientError | None = None
        max_rounds = 2 if len(candidate_urls) <= 3 else 1
        for round_idx in range(max_rounds):
            for pdf_url in candidate_urls:
                dl_headers = build_zxx_auth_headers(pdf_url, "GET", secrets)
                try:
                    status_code, data = await self._download_binary_stream(
                        pdf_url, cfg, headers=dl_headers, timeout=pdf_timeout
                    )
                except ZxxClientError as exc:
                    logger.warning("智慧平台节点下载失败（第 %s 轮，将切换下一节点）%s: %s", round_idx + 1, pdf_url[:80], exc)
                    last_error = exc
                    continue

                if status_code in (401, 403):
                    raise ZxxClientError(
                        "AUTH_EXPIRED",
                        "下载教材 PDF 鉴权失败，请重新登录平台或手工下载后导入。",
                        preview_url=preview_url,
                    )
                if status_code != 200:
                    last_error = ZxxClientError(
                        "HTTP_ERROR",
                        f"下载教材 PDF 失败（HTTP {status_code}）",
                        preview_url=preview_url,
                    )
                    continue

                head_lower = data[:512].decode("latin1", errors="ignore").lower()
                if not data.startswith(b"%PDF") or any(m in head_lower for m in _CAPTCHA_MARKERS):
                    last_error = ZxxClientError(
                        "CAPTCHA_OR_FORBIDDEN",
                        "平台返回了非 PDF 内容或验证页，请通过浏览器打开官方预览页下载后使用「本地 PDF 导入」。",
                        preview_url=preview_url,
                    )
                    continue
                return data, meta
            if round_idx + 1 < max_rounds:
                await asyncio.sleep(0.8)

        raise last_error or ZxxClientError(
            "HTTP_ERROR",
            "所有教材存储节点下载均失败，请稍后重试或使用本地 PDF 导入。",
            preview_url=preview_url,
        )
