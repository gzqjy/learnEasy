"""天津教材版本映射与试卷蓝图注册表：只读 YAML 出厂基线 + SQLite 覆写层合并管理。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from app.db.connection import DatabaseManager
from app.tianjin.models import ExamBlueprint, TextbookVersionEntry

VersionKey = tuple[str, str, str, str]


def _version_key(entry: TextbookVersionEntry) -> VersionKey:
    """生成用于覆写匹配的版本唯一键 (stage, grade, term, subject)。"""
    return (entry.stage, entry.grade, entry.term, entry.subject)


def _version_business_fields(dump: dict[str, Any]) -> dict[str, Any]:
    """提取用于差量比对的教材版本核心业务字段（排除区县归属字段 district）。"""
    return {k: v for k, v in dump.items() if k != "district"}


def _version_override_row_id(entry: TextbookVersionEntry, district: str) -> str:
    """生成 tianjin_version_overrides 表的确定性主键，确保同区同学段年级学期学科幂等覆写。"""
    return f"{district}::{entry.stage}::{entry.grade}::{entry.term}::{entry.subject}"


class TianjinRegistry:
    """统一管理天津只读出厂 YAML 基线与 SQLite 用户自定义覆写层。"""

    def __init__(
        self,
        versions_yaml: Path | str,
        blueprints_yaml: Path | str,
        db: DatabaseManager,
    ) -> None:
        self.versions_yaml = Path(versions_yaml)
        self.blueprints_yaml = Path(blueprints_yaml)
        self.db = db

        # 仅在内存按只读文件的 (mtime_ns, size) 缓存解析结果，绝不写入磁盘 YAML
        self._versions_cache_sig: tuple[int, int] | None = None
        self._versions_cache: tuple[list[TextbookVersionEntry], dict[str, list[TextbookVersionEntry]]] | None = None
        self._blueprints_cache_sig: tuple[int, int] | None = None
        self._blueprints_cache: list[ExamBlueprint] | None = None

        # 构造时即验证两份基线文件存在且格式合法，绝不尝试写入磁盘 YAML
        self._load_baseline_versions()
        self._load_baseline_blueprints()

    def _read_yaml_dict(self, path: Path, label: str) -> dict[str, Any]:
        """以只读方式读取并安全解析 YAML 根节点字典。"""
        if not path.is_file():
            raise FileNotFoundError(f"未找到天津{label}基线配置文件: {path}")
        try:
            content = path.read_text(encoding="utf-8")
            parsed = yaml.safe_load(content)
        except Exception as exc:
            raise ValueError(f"解析天津{label}基线文件 {path} 失败: {exc}") from exc

        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise ValueError(f"天津{label}基线文件 {path} 根节点必须为映射对象")
        return parsed

    def _load_baseline_versions(
        self,
    ) -> tuple[list[TextbookVersionEntry], dict[str, list[TextbookVersionEntry]]]:
        """从只读 YAML 加载默认教材版本清单及区县覆盖基线（按文件签名缓存，零写操作）。"""
        if not self.versions_yaml.is_file():
            raise FileNotFoundError(f"未找到天津教材版本映射基线配置文件: {self.versions_yaml}")
        stat = self.versions_yaml.stat()
        sig = (stat.st_mtime_ns, stat.st_size)
        if self._versions_cache is not None and self._versions_cache_sig == sig:
            cached_default, cached_districts = self._versions_cache
            return (
                [item.model_copy(deep=True) for item in cached_default],
                {
                    d_name: [item.model_copy(deep=True) for item in items]
                    for d_name, items in cached_districts.items()
                },
            )

        data = self._read_yaml_dict(self.versions_yaml, "教材版本映射")

        raw_entries = data.get("entries", [])
        if not isinstance(raw_entries, list):
            raise ValueError(f"教材版本基线文件 {self.versions_yaml} 中的 entries 必须为列表")

        default_entries: list[TextbookVersionEntry] = []
        for idx, item in enumerate(raw_entries):
            if not isinstance(item, dict):
                raise ValueError(f"教材版本基线 entries[{idx}] 必须为映射对象")
            payload = dict(item)
            payload.setdefault("district", "default")
            default_entries.append(TextbookVersionEntry.model_validate(payload))

        raw_districts = data.get("district_overrides", {})
        if raw_districts is None:
            raw_districts = {}
        if not isinstance(raw_districts, dict):
            raise ValueError(
                f"教材版本基线文件 {self.versions_yaml} 中的 district_overrides 必须为映射对象"
            )

        district_map: dict[str, list[TextbookVersionEntry]] = {}
        for district_name, items in raw_districts.items():
            norm_district = str(district_name).strip()
            if not norm_district or not isinstance(items, list):
                raise ValueError(
                    f"教材版本基线 district_overrides['{district_name}'] 必须为非空键名及列表"
                )
            parsed_items: list[TextbookVersionEntry] = []
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    raise ValueError(
                        f"教材版本基线 district_overrides['{norm_district}'][{idx}] 必须为映射对象"
                    )
                payload = dict(item)
                payload["district"] = norm_district
                parsed_items.append(TextbookVersionEntry.model_validate(payload))
            district_map[norm_district] = parsed_items

        self._versions_cache_sig = sig
        self._versions_cache = (default_entries, district_map)
        return (
            [item.model_copy(deep=True) for item in default_entries],
            {
                d_name: [item.model_copy(deep=True) for item in items]
                for d_name, items in district_map.items()
            },
        )

    def _load_baseline_blueprints(self) -> list[ExamBlueprint]:
        """从只读 YAML 加载出厂标准试卷蓝图，并执行全部刚性分值校验（按文件签名缓存）。"""
        if not self.blueprints_yaml.is_file():
            raise FileNotFoundError(f"未找到天津试卷蓝图基线配置文件: {self.blueprints_yaml}")
        stat = self.blueprints_yaml.stat()
        sig = (stat.st_mtime_ns, stat.st_size)
        if self._blueprints_cache is not None and self._blueprints_cache_sig == sig:
            return [bp.model_copy(deep=True) for bp in self._blueprints_cache]

        data = self._read_yaml_dict(self.blueprints_yaml, "试卷蓝图")
        raw_blueprints = data.get("blueprints", [])
        if not isinstance(raw_blueprints, list):
            raise ValueError(f"试卷蓝图基线文件 {self.blueprints_yaml} 中的 blueprints 必须为列表")

        blueprints: list[ExamBlueprint] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_blueprints):
            if not isinstance(item, dict):
                raise ValueError(f"试卷蓝图基线 blueprints[{idx}] 必须为映射对象")
            payload = dict(item)
            payload["is_custom"] = False
            bp = ExamBlueprint.model_validate(payload)
            if bp.id in seen_ids:
                raise ValueError(f"试卷蓝图基线存在重复 ID: '{bp.id}'")
            seen_ids.add(bp.id)
            blueprints.append(bp)

        self._blueprints_cache_sig = sig
        self._blueprints_cache = blueprints
        return [bp.model_copy(deep=True) for bp in blueprints]

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        """检查当前 SQLite 数据库是否已创建指定业务表。"""
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        return row is not None

    def _load_db_version_overrides(self) -> list[TextbookVersionEntry]:
        """读取 SQLite tianjin_version_overrides 表中的用户覆写记录。"""
        if not self.db.db_path.exists():
            return []
        with self.db.connect() as conn:
            if not self._table_exists(conn, "tianjin_version_overrides"):
                return []
            rows = conn.execute(
                """
                SELECT stage, grade, term, subject, district, publisher_version, edition_year, override_json
                FROM tianjin_version_overrides
                ORDER BY updated_at ASC, id ASC
                """
            ).fetchall()

        entries: list[TextbookVersionEntry] = []
        for row in rows:
            raw_json = row["override_json"] or "{}"
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"SQLite tianjin_version_overrides override_json 解析失败: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("SQLite tianjin_version_overrides override_json 必须为 JSON 对象")

            merged_payload = {
                **parsed,
                "stage": row["stage"],
                "grade": row["grade"],
                "term": row["term"],
                "subject": row["subject"],
                "district": row["district"] or "default",
                "publisher_version": row["publisher_version"],
                "edition_year": row["edition_year"],
            }
            entries.append(TextbookVersionEntry.model_validate(merged_payload))
        return entries

    def _load_db_custom_blueprints(self) -> list[ExamBlueprint]:
        """读取 SQLite custom_exam_blueprints 表中已启用的自定义/覆写蓝图。"""
        if not self.db.db_path.exists():
            return []
        with self.db.connect() as conn:
            if not self._table_exists(conn, "custom_exam_blueprints"):
                return []
            rows = conn.execute(
                """
                SELECT id, base_blueprint_key, name, stage, subject, exam_type, blueprint_json
                FROM custom_exam_blueprints
                WHERE is_active = 1
                ORDER BY updated_at ASC, id ASC
                """
            ).fetchall()

        blueprints: list[ExamBlueprint] = []
        for row in rows:
            raw_json = row["blueprint_json"] or "{}"
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                raise ValueError(f"SQLite custom_exam_blueprints '{row['id']}' JSON 解析失败: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"SQLite custom_exam_blueprints '{row['id']}' 必须为 JSON 对象")

            merged_payload = {
                **parsed,
                "id": row["id"],
                "base_blueprint_key": row["base_blueprint_key"],
                "name": row["name"],
                "stage": row["stage"],
                "subject": row["subject"],
                "exam_type": row["exam_type"],
                "is_custom": True,
            }
            blueprints.append(ExamBlueprint.model_validate(merged_payload))
        return blueprints

    @staticmethod
    def _upsert_version_into_conn(
        conn: sqlite3.Connection,
        normalized: TextbookVersionEntry,
        district: str,
    ) -> None:
        """在现有数据库事务连接内幂等写入一条教材版本覆写记录。"""
        row_id = _version_override_row_id(normalized, district)
        override_json = json.dumps(normalized.model_dump(mode="json"), ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO tianjin_version_overrides (
                id, stage, grade, term, subject, district, publisher_version, edition_year, override_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(id) DO UPDATE SET
                stage = excluded.stage,
                grade = excluded.grade,
                term = excluded.term,
                subject = excluded.subject,
                district = excluded.district,
                publisher_version = excluded.publisher_version,
                edition_year = excluded.edition_year,
                override_json = excluded.override_json,
                updated_at = excluded.updated_at
            """,
            (
                row_id,
                normalized.stage,
                normalized.grade,
                normalized.term,
                normalized.subject,
                district,
                normalized.publisher_version,
                normalized.edition_year,
                override_json,
            ),
        )

    @staticmethod
    def _upsert_blueprint_into_conn(
        conn: sqlite3.Connection,
        normalized: ExamBlueprint,
    ) -> None:
        """在现有数据库事务连接内幂等写入一条自定义或覆写试卷蓝图。"""
        blueprint_json = json.dumps(normalized.model_dump(mode="json"), ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO custom_exam_blueprints (
                id, base_blueprint_key, name, stage, subject, exam_type, blueprint_json, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, datetime('now'))
            ON CONFLICT(id) DO UPDATE SET
                base_blueprint_key = excluded.base_blueprint_key,
                name = excluded.name,
                stage = excluded.stage,
                subject = excluded.subject,
                exam_type = excluded.exam_type,
                blueprint_json = excluded.blueprint_json,
                is_active = 1,
                updated_at = excluded.updated_at
            """,
            (
                normalized.id,
                normalized.base_blueprint_key,
                normalized.name,
                normalized.stage,
                normalized.subject,
                normalized.exam_type,
                blueprint_json,
            ),
        )

    def list_versions(
        self,
        stage: str | None = None,
        subject: str | None = None,
        district: str | None = None,
    ) -> list[TextbookVersionEntry]:
        """查询合并后的天津教材版本清单，叠加顺序：出厂默认 -> SQLite默认 -> YAML区县 -> SQLite区县。"""
        target_district = (district or "default").strip() or "default"
        default_entries, yaml_district_map = self._load_baseline_versions()
        db_overrides = self._load_db_version_overrides()

        merged: dict[VersionKey, TextbookVersionEntry] = {
            _version_key(entry): entry for entry in default_entries
        }
        for entry in db_overrides:
            if entry.district == "default":
                merged[_version_key(entry)] = entry

        if target_district != "default":
            for entry in yaml_district_map.get(target_district, []):
                merged[_version_key(entry)] = entry
            for entry in db_overrides:
                if entry.district == target_district:
                    merged[_version_key(entry)] = entry

        result: list[TextbookVersionEntry] = []
        for entry in merged.values():
            if stage is not None and entry.stage != stage:
                continue
            if subject is not None and entry.subject != subject:
                continue
            result.append(entry)
        return result

    def upsert_version_override(
        self,
        entry: TextbookVersionEntry,
        district: str = "default",
    ) -> TextbookVersionEntry:
        """将教材版本覆写写入 SQLite tianjin_version_overrides 表，绝不修改磁盘 YAML。"""
        explicit_district = (district or "").strip()
        target_district = (
            explicit_district
            if explicit_district and explicit_district != "default"
            else (entry.district.strip() or "default")
        )
        normalized = TextbookVersionEntry.model_validate(
            {**entry.model_dump(), "district": target_district}
        )

        self.db.run_migrations()
        with self.db.connect() as conn:
            self._upsert_version_into_conn(conn, normalized, target_district)
        return normalized

    def reset_version_overrides(self) -> int:
        """清空全部 Web 端教材版本覆写记录，恢复出厂基线与 YAML 区县规则，返回删除行数。"""
        if not self.db.db_path.exists():
            return 0
        with self.db.connect() as conn:
            if not self._table_exists(conn, "tianjin_version_overrides"):
                return 0
            cursor = conn.execute("DELETE FROM tianjin_version_overrides")
            return int(cursor.rowcount)

    def list_blueprints(
        self,
        stage: str | None = None,
        subject: str | None = None,
        exam_type: str | None = None,
    ) -> list[ExamBlueprint]:
        """查询合并后的试卷蓝图列表（出厂基线 + SQLite 自定义/覆写蓝图）。"""
        baseline_blueprints = self._load_baseline_blueprints()
        custom_blueprints = self._load_db_custom_blueprints()

        merged: dict[str, ExamBlueprint] = {bp.id: bp for bp in baseline_blueprints}
        for custom_bp in custom_blueprints:
            merged[custom_bp.id] = custom_bp

        result: list[ExamBlueprint] = []
        for bp in merged.values():
            if stage is not None and bp.stage != stage:
                continue
            if subject is not None and bp.subject != subject:
                continue
            if exam_type is not None and bp.exam_type != exam_type:
                continue
            result.append(bp)
        return result

    def get_blueprint(self, blueprint_id: str) -> ExamBlueprint:
        """按 ID 获取生效中的试卷蓝图，不存在时抛出 KeyError。"""
        for bp in self.list_blueprints():
            if bp.id == blueprint_id:
                return bp
        raise KeyError(f"未找到 ID 为 '{blueprint_id}' 的试卷蓝图")

    def save_custom_blueprint(self, blueprint: ExamBlueprint) -> ExamBlueprint:
        """将自定义或覆写试卷蓝图校验后保存至 SQLite custom_exam_blueprints 表。"""
        normalized = ExamBlueprint.model_validate(
            {**blueprint.model_dump(), "is_custom": True}
        )
        self.db.run_migrations()
        with self.db.connect() as conn:
            self._upsert_blueprint_into_conn(conn, normalized)
        return normalized

    def reset_custom_blueprints(self) -> int:
        """清空全部用户自定义/覆写试卷蓝图，恢复出厂蓝图基线，返回删除行数。"""
        if not self.db.db_path.exists():
            return 0
        with self.db.connect() as conn:
            if not self._table_exists(conn, "custom_exam_blueprints"):
                return 0
            cursor = conn.execute("DELETE FROM custom_exam_blueprints")
            return int(cursor.rowcount)

    def export_bundle(self) -> dict[str, Any]:
        """导出当前合并视图及 SQLite 自定义覆写配置包，供备份迁移与导入还原。"""
        _, yaml_district_map = self._load_baseline_versions()
        db_versions = self._load_db_version_overrides()
        db_blueprints = self._load_db_custom_blueprints()

        all_districts: list[str] = ["default"]
        for d in list(yaml_district_map.keys()) + [v.district for v in db_versions]:
            if d not in all_districts:
                all_districts.append(d)

        merged_versions = {
            d: [v.model_dump(mode="json") for v in self.list_versions(district=d)]
            for d in all_districts
        }
        merged_blueprints = [bp.model_dump(mode="json") for bp in self.list_blueprints()]

        return {
            "schema_version": 1,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "version_overrides": [v.model_dump(mode="json") for v in db_versions],
            "custom_blueprints": [bp.model_dump(mode="json") for bp in db_blueprints],
            "merged_versions": merged_versions,
            "merged_blueprints": merged_blueprints,
        }

    def _extract_versions_from_payload(self, payload: dict[str, Any]) -> list[TextbookVersionEntry]:
        """从导入配置包提取并预校验待写入的版本覆写条目。"""
        if "version_overrides" in payload:
            raw_list = payload["version_overrides"]
            if not isinstance(raw_list, list):
                raise ValueError("导入包的 version_overrides 字段必须为列表")
            return [TextbookVersionEntry.model_validate(item) for item in raw_list]

        if "merged_versions" not in payload:
            return []

        raw_merged = payload["merged_versions"]
        default_entries, yaml_district_map = self._load_baseline_versions()
        baseline_by_district: dict[str, dict[VersionKey, dict[str, Any]]] = {
            "default": {
                _version_key(e): _version_business_fields(e.model_dump(mode="json"))
                for e in default_entries
            }
        }
        for d_name, d_entries in yaml_district_map.items():
            combined = dict(baseline_by_district["default"])
            for e in d_entries:
                combined[_version_key(e)] = _version_business_fields(e.model_dump(mode="json"))
            baseline_by_district[d_name] = combined

        extracted: list[TextbookVersionEntry] = []
        if isinstance(raw_merged, dict):
            for district_name, items in raw_merged.items():
                if not isinstance(items, list):
                    raise ValueError(f"导入包 merged_versions['{district_name}'] 必须为列表")
                norm_district = str(district_name).strip() or "default"
                base_map = baseline_by_district.get(norm_district, baseline_by_district["default"])
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError("导入包教材版本条目必须为对象")
                    entry = TextbookVersionEntry.model_validate({**item, "district": norm_district})
                    base_fields = base_map.get(_version_key(entry))
                    if base_fields is None or base_fields != _version_business_fields(
                        entry.model_dump(mode="json")
                    ):
                        extracted.append(entry)
            return extracted

        if isinstance(raw_merged, list):
            for item in raw_merged:
                if not isinstance(item, dict):
                    raise ValueError("导入包教材版本条目必须为对象")
                entry = TextbookVersionEntry.model_validate(item)
                base_map = baseline_by_district.get(entry.district, baseline_by_district["default"])
                base_fields = base_map.get(_version_key(entry))
                if base_fields is None or base_fields != _version_business_fields(
                    entry.model_dump(mode="json")
                ):
                    extracted.append(entry)
            return extracted

        raise ValueError("导入包的 merged_versions 字段格式无效")

    def _extract_blueprints_from_payload(self, payload: dict[str, Any]) -> list[ExamBlueprint]:
        """从导入配置包提取并预校验待写入的自定义/覆写试卷蓝图。"""
        if "custom_blueprints" in payload:
            raw_list = payload["custom_blueprints"]
            if not isinstance(raw_list, list):
                raise ValueError("导入包的 custom_blueprints 字段必须为列表")
            return [
                ExamBlueprint.model_validate({**item, "is_custom": True})
                if isinstance(item, dict)
                else ExamBlueprint.model_validate(item)
                for item in raw_list
            ]

        if "merged_blueprints" not in payload:
            return []

        raw_merged = payload["merged_blueprints"]
        if not isinstance(raw_merged, list):
            raise ValueError("导入包的 merged_blueprints 字段必须为列表")

        baseline_map = {
            bp.id: bp.model_dump(mode="json") for bp in self._load_baseline_blueprints()
        }
        extracted: list[ExamBlueprint] = []
        for item in raw_merged:
            if not isinstance(item, dict):
                raise ValueError("导入包蓝图条目必须为对象")
            candidate = ExamBlueprint.model_validate(item)
            base_dump = baseline_map.get(candidate.id)
            if candidate.is_custom or base_dump is None or base_dump != candidate.model_dump(mode="json"):
                extracted.append(
                    ExamBlueprint.model_validate({**candidate.model_dump(), "is_custom": True})
                )
        return extracted

    def import_bundle(self, payload: dict[str, Any]) -> dict[str, int]:
        """全量预校验并在单事务中原子导入版本覆写与自定义试卷蓝图，返回导入数量统计。"""
        if not isinstance(payload, dict):
            raise ValueError("导入配置包 payload 必须为字典对象")

        versions_to_import = self._extract_versions_from_payload(payload)
        blueprints_to_import = self._extract_blueprints_from_payload(payload)

        if versions_to_import or blueprints_to_import:
            self.db.run_migrations()
            with self.db.connect() as conn:
                for entry in versions_to_import:
                    self._upsert_version_into_conn(conn, entry, entry.district)
                for bp in blueprints_to_import:
                    self._upsert_blueprint_into_conn(conn, bp)

        return {
            "version_overrides": len(versions_to_import),
            "custom_blueprints": len(blueprints_to_import),
        }
