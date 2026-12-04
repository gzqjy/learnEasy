"""Task 2 单元测试：天津教材版本映射、只读 YAML 基线、SQLite 覆写层与蓝图刚性分值校验。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from app.db.connection import DatabaseManager
from app.tianjin.models import BlueprintSection, ExamBlueprint, TextbookVersionEntry
from app.tianjin.registry import TianjinRegistry

REPO_ROOT = Path(__file__).resolve().parents[3]
VERSIONS_YAML = REPO_ROOT / "configs" / "tianjin" / "textbook_versions.yaml"
BLUEPRINTS_YAML = REPO_ROOT / "configs" / "tianjin" / "exam_blueprints.yaml"


def _file_sha256(path: Path) -> str:
    """计算指定磁盘文件的 SHA-256 摘要，用于验证只读 YAML 未被篡改。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_baseline_covers_primary_junior_senior_tianjin_standards(tmp_path: Path) -> None:
    """验证只读基线完整覆盖小初高天津主流教材与考情蓝图，且所有蓝图大题分值之和严格等于 total_score。"""
    assert VERSIONS_YAML.exists(), f"缺失天津教材版本基线文件: {VERSIONS_YAML}"
    assert BLUEPRINTS_YAML.exists(), f"缺失天津试卷蓝图基线文件: {BLUEPRINTS_YAML}"

    # 确认两份基线 YAML 均可被安全解析
    raw_versions = yaml.safe_load(VERSIONS_YAML.read_text(encoding="utf-8"))
    raw_blueprints = yaml.safe_load(BLUEPRINTS_YAML.read_text(encoding="utf-8"))
    assert isinstance(raw_versions, dict)
    assert isinstance(raw_blueprints, dict)

    db = DatabaseManager(tmp_path / "tianjin_baseline.db")
    db.run_migrations()
    registry = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db)

    # 1. 验证小学教材版本（语文统编、数学人教、英语3-6年级人教精通、道法统编、科学教科）
    primary_versions = registry.list_versions(stage="primary")
    assert primary_versions
    assert any(v.subject == "英语" and "人教精通" in v.publisher_version for v in primary_versions)
    assert any(v.subject == "数学" and "人教" in v.publisher_version for v in primary_versions)
    assert any(v.subject == "语文" and "统编" in v.publisher_version for v in primary_versions)
    assert any(v.subject == "道德与法治" and "统编" in v.publisher_version for v in primary_versions)
    assert any(v.subject == "科学" and "教科" in v.publisher_version for v in primary_versions)

    # 2. 验证初中教材版本（外研英语、人教数学/理化生地、统编语道史）
    junior_versions = registry.list_versions(stage="junior")
    assert junior_versions
    assert any(v.subject == "英语" and "外研" in v.publisher_version for v in junior_versions)
    assert any(v.subject == "数学" and "人教" in v.publisher_version for v in junior_versions)
    assert any(v.subject == "物理" and "人教" in v.publisher_version for v in junior_versions)
    assert any(v.subject == "化学" and "人教" in v.publisher_version for v in junior_versions)
    assert any(v.subject == "语文" and "统编" in v.publisher_version for v in junior_versions)

    # 3. 验证高中教材版本（统编语史政、人教A数学、外研英语、人教理化生地，覆盖必修与选择性必修）
    senior_versions = registry.list_versions(stage="senior")
    assert senior_versions
    assert any(v.subject == "数学" and "人教A" in v.publisher_version for v in senior_versions)
    assert any(v.subject == "英语" and "外研" in v.publisher_version for v in senior_versions)
    assert any(v.subject == "语文" and "统编" in v.publisher_version for v in senior_versions)
    assert any("必修" in v.term for v in senior_versions)
    assert any("选择性必修" in v.term for v in senior_versions)
    for v in primary_versions + junior_versions + senior_versions:
        assert len(v.zxx_tag_keywords) >= 1, f"教材条目缺少 zxx_tag_keywords: {v}"

    # 4. 验证全部蓝图加载成功且大题分值严格等于 total_score
    all_blueprints = registry.list_blueprints()
    assert len(all_blueprints) >= 30
    for bp in all_blueprints:
        section_sum = sum(sec.effective_total_score for sec in bp.sections)
        assert abs(section_sum - bp.total_score) <= 1e-6, (
            f"蓝图 {bp.id} 大题分值之和 {section_sum} 与 total_score {bp.total_score} 不一致"
        )
        assert bp.is_custom is False

    # 5. 验证小学主科 100 分制覆盖四类考型
    for subj in ("语文", "数学", "英语", "科学"):
        for exam_type in ("unit", "monthly", "midterm", "final"):
            matched = registry.list_blueprints(stage="primary", subject=subj, exam_type=exam_type)
            assert matched, f"缺少小学 {subj} {exam_type} 蓝图"
            assert matched[0].total_score == 100

    # 6. 验证天津初中核心考情蓝图：数学 120 分（12×3 + 6×3 + 7解=66）、英语 120 分含听力、理化 100 分
    junior_math_final = registry.list_blueprints(stage="junior", subject="数学", exam_type="final")
    assert len(junior_math_final) == 1
    assert junior_math_final[0].total_score == 120
    assert any(s.count == 12 and s.score_per_question == 3 for s in junior_math_final[0].sections)
    assert any(s.count == 6 and s.score_per_question == 3 for s in junior_math_final[0].sections)
    assert any(s.count == 7 and s.effective_total_score == 66 for s in junior_math_final[0].sections)

    junior_eng_final = registry.list_blueprints(stage="junior", subject="英语", exam_type="final")
    assert len(junior_eng_final) == 1
    assert junior_eng_final[0].total_score == 120
    assert any(s.is_listening and s.is_grouped for s in junior_eng_final[0].sections)

    for subj in ("物理", "化学", "生物", "道德与法治", "历史", "地理"):
        bps = registry.list_blueprints(stage="junior", subject=subj, exam_type="final")
        assert bps and bps[0].total_score == 100

    # 7. 验证天津高中核心考情蓝图：数学 150 分（9×5 + 6×5 + 5解=75）、英语 150 分含听力、语文 150 分、选考六科 100 分
    senior_math_final = registry.list_blueprints(stage="senior", subject="数学", exam_type="final")
    assert len(senior_math_final) == 1
    assert senior_math_final[0].total_score == 150
    assert any(s.count == 9 and s.score_per_question == 5 for s in senior_math_final[0].sections)
    assert any(s.count == 6 and s.score_per_question == 5 for s in senior_math_final[0].sections)
    assert any(s.count == 5 and s.effective_total_score == 75 for s in senior_math_final[0].sections)

    senior_eng_final = registry.list_blueprints(stage="senior", subject="英语", exam_type="final")
    assert len(senior_eng_final) == 1
    assert senior_eng_final[0].total_score == 150
    assert any(s.is_listening and s.is_grouped for s in senior_eng_final[0].sections)

    senior_chi_final = registry.list_blueprints(stage="senior", subject="语文", exam_type="final")
    assert len(senior_chi_final) == 1
    assert senior_chi_final[0].total_score == 150

    for subj in ("物理", "化学", "生物", "思想政治", "历史", "地理"):
        bps = registry.list_blueprints(stage="senior", subject=subj, exam_type="final")
        assert bps and bps[0].total_score == 100


def test_district_override_and_web_override_do_not_modify_yaml_file(tmp_path: Path) -> None:
    """验证区县配置覆盖与 Web SQLite 覆写生效且绝对不篡改磁盘 YAML，reset_* 后恢复出厂基线。"""
    versions_mtime_before = VERSIONS_YAML.stat().st_mtime_ns
    blueprints_mtime_before = BLUEPRINTS_YAML.stat().st_mtime_ns
    versions_hash_before = _file_sha256(VERSIONS_YAML)
    blueprints_hash_before = _file_sha256(BLUEPRINTS_YAML)

    db = DatabaseManager(tmp_path / "tianjin_override.db")
    db.run_migrations()
    registry = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db)

    # 1. 验证 YAML 预置区县覆写：滨海新区小学科学（人教鄂教版）与默认区（教科版）区分生效
    default_science = registry.list_versions(stage="primary", subject="科学", district="default")
    binhai_science = registry.list_versions(stage="primary", subject="科学", district="binhai")
    assert any("教科" in v.publisher_version for v in default_science)
    assert any("人教鄂教" in v.publisher_version for v in binhai_science)

    # 2. 通过 Web 覆写接口写入滨海新区科学教材覆盖与 default 覆写
    web_binhai_entry = TextbookVersionEntry(
        stage="primary",
        grade="3",
        term="上册",
        subject="科学",
        publisher_version="青岛版",
        edition_year="2025",
        zxx_tag_keywords=["小学", "科学", "三年级", "上册", "青岛版"],
        district="binhai",
        notes="滨海新区试点校临时覆写",
    )
    saved_entry = registry.upsert_version_override(web_binhai_entry, district="binhai")
    assert saved_entry.publisher_version == "青岛版"
    assert saved_entry.district == "binhai"

    binhai_after = registry.list_versions(stage="primary", subject="科学", district="binhai")
    grade3_up = [v for v in binhai_after if v.grade == "3" and v.term == "上册"]
    assert len(grade3_up) == 1
    assert grade3_up[0].publisher_version == "青岛版"
    assert grade3_up[0].edition_year == "2025"

    # 验证默认区并未被滨海覆写污染
    default_after = registry.list_versions(stage="primary", subject="科学", district="default")
    default_grade3_up = [v for v in default_after if v.grade == "3" and v.term == "上册"]
    assert len(default_grade3_up) == 1
    assert "教科" in default_grade3_up[0].publisher_version

    # 3. 覆写一个已有基线蓝图，并新增一个自定义蓝图
    base_bp = registry.list_blueprints(stage="junior", subject="数学", exam_type="unit")[0]
    overridden_bp = ExamBlueprint(
        id=base_bp.id,
        name="天津初中数学单元测（教研室定制版）",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=100,
        duration_minutes=50,
        difficulty_ratio={"easy": 0.5, "medium": 0.4, "hard": 0.1},
        sections=[
            BlueprintSection(title="一、选择题", question_type="single_choice", count=8, score_per_question=4.0),
            BlueprintSection(title="二、填空题", question_type="fill_blank", count=4, score_per_question=4.0),
            BlueprintSection(title="三、解答题", question_type="short_answer", count=4, section_total_score=52.0),
        ],
        base_blueprint_key=base_bp.id,
    )
    saved_overridden = registry.save_custom_blueprint(overridden_bp)
    assert saved_overridden.is_custom is True

    extra_custom_bp = ExamBlueprint(
        id="custom_tj_junior_eng_speaking",
        name="天津初中英语校本专项卷",
        stage="junior",
        subject="英语",
        exam_type="monthly",
        total_score=100,
        duration_minutes=60,
        difficulty_ratio={"easy": 0.6, "medium": 0.3, "hard": 0.1},
        sections=[
            BlueprintSection(
                title="一、听力理解",
                question_type="listening_choice",
                count=2,
                section_total_score=20.0,
                is_grouped=True,
                is_listening=True,
                sub_question_count_per_group=5,
            ),
            BlueprintSection(title="二、单项选择", question_type="single_choice", count=20, score_per_question=1.5),
            BlueprintSection(
                title="三、阅读理解",
                question_type="reading_comprehension",
                count=2,
                section_total_score=30.0,
                is_grouped=True,
                sub_question_count_per_group=5,
            ),
            BlueprintSection(title="四、书面表达", question_type="writing", count=1, score_per_question=20.0),
        ],
        base_blueprint_key=None,
    )
    registry.save_custom_blueprint(extra_custom_bp)

    fetched_override = registry.get_blueprint(base_bp.id)
    assert fetched_override.name == "天津初中数学单元测（教研室定制版）"
    assert fetched_override.duration_minutes == 50
    assert fetched_override.is_custom is True
    assert registry.get_blueprint("custom_tj_junior_eng_speaking").total_score == 100

    # 4. 关键红线断言：磁盘 YAML 文件的 mtime 与 SHA-256 完全未变
    assert VERSIONS_YAML.stat().st_mtime_ns == versions_mtime_before
    assert BLUEPRINTS_YAML.stat().st_mtime_ns == blueprints_mtime_before
    assert _file_sha256(VERSIONS_YAML) == versions_hash_before
    assert _file_sha256(BLUEPRINTS_YAML) == blueprints_hash_before

    # 5. 一键恢复默认后，Web 覆写清除，恢复出厂基线与 YAML 区县规则
    reset_v_count = registry.reset_version_overrides()
    reset_b_count = registry.reset_custom_blueprints()
    assert reset_v_count == 1
    assert reset_b_count == 2

    binhai_reset = [
        v for v in registry.list_versions(stage="primary", subject="科学", district="binhai")
        if v.grade == "3" and v.term == "上册"
    ]
    assert len(binhai_reset) == 1
    assert "人教鄂教" in binhai_reset[0].publisher_version

    restored_bp = registry.get_blueprint(base_bp.id)
    assert restored_bp.is_custom is False
    assert restored_bp.name == base_bp.name
    with pytest.raises(KeyError):
        registry.get_blueprint("custom_tj_junior_eng_speaking")


def test_invalid_blueprint_total_score_or_negative_count_rejected() -> None:
    """验证蓝图大题分值与 total_score 不匹配、count <= 0 或非法难度比例均抛出 ValueError。"""
    # 1. 大题分值之和不等于 total_score
    with pytest.raises(ValueError, match="分值"):
        ExamBlueprint(
            id="invalid_total_bp",
            name="总分不匹配蓝图",
            stage="junior",
            subject="数学",
            exam_type="unit",
            total_score=100,
            duration_minutes=60,
            difficulty_ratio={"easy": 0.6, "medium": 0.3, "hard": 0.1},
            sections=[
                BlueprintSection(title="选择题", question_type="single_choice", count=10, score_per_question=3.0),
                BlueprintSection(title="填空题", question_type="fill_blank", count=5, score_per_question=4.0),
            ],
        )

    # 2. count <= 0（负数与 0）
    with pytest.raises(ValueError):
        BlueprintSection(title="无效题量", question_type="single_choice", count=0, score_per_question=3.0)

    with pytest.raises(ValueError):
        BlueprintSection(title="负题量", question_type="single_choice", count=-2, score_per_question=3.0)

    # 3. score_per_question <= 0 或两者皆空或相互冲突
    with pytest.raises(ValueError):
        BlueprintSection(title="零分题", question_type="single_choice", count=5, score_per_question=0.0)

    with pytest.raises(ValueError):
        BlueprintSection(title="无分值题", question_type="single_choice", count=5)

    with pytest.raises(ValueError):
        BlueprintSection(
            title="分值冲突题",
            question_type="single_choice",
            count=5,
            score_per_question=2.0,
            section_total_score=15.0,
        )

    # 4. 难度比例总和不为 1.0 或存在负项
    with pytest.raises(ValueError):
        ExamBlueprint(
            id="invalid_ratio_sum",
            name="难度比例不合",
            stage="primary",
            subject="数学",
            exam_type="unit",
            total_score=100,
            duration_minutes=60,
            difficulty_ratio={"easy": 0.5, "medium": 0.3, "hard": 0.1},
            sections=[BlueprintSection(title="计算", question_type="calculation", count=10, score_per_question=10.0)],
        )

    with pytest.raises(ValueError):
        ExamBlueprint(
            id="invalid_ratio_negative",
            name="负难度比例",
            stage="primary",
            subject="数学",
            exam_type="unit",
            total_score=100,
            duration_minutes=60,
            difficulty_ratio={"easy": -0.1, "medium": 0.6, "hard": 0.5},
            sections=[BlueprintSection(title="计算", question_type="calculation", count=10, score_per_question=10.0)],
        )


def test_export_and_import_merged_bundle_roundtrip(tmp_path: Path) -> None:
    """验证导出配置包并在全新 SQLite 实例导入后，全部版本覆写与自定义蓝图完整还原。"""
    db_src = DatabaseManager(tmp_path / "src.db")
    db_src.run_migrations()
    reg_src = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db_src)

    # 在源库写入两项覆写（一条区县版本覆写 + 一条自定义蓝图）
    reg_src.upsert_version_override(
        TextbookVersionEntry(
            stage="junior",
            grade="7",
            term="上册",
            subject="英语",
            publisher_version="人教版(实验覆写)",
            edition_year="2025",
            zxx_tag_keywords=["初中", "英语", "七年级", "人教版"],
            notes="模拟学校特殊选材",
        ),
        district="heping",
    )
    reg_src.save_custom_blueprint(
        ExamBlueprint(
            id="custom_roundtrip_physics",
            name="高一物理周测自定义蓝图",
            stage="senior",
            subject="物理",
            exam_type="unit",
            total_score=100,
            duration_minutes=45,
            difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
            sections=[
                BlueprintSection(title="一、单选题", question_type="single_choice", count=8, score_per_question=5.0),
                BlueprintSection(title="二、多选题", question_type="multi_choice", count=4, score_per_question=5.0),
                BlueprintSection(
                    title="三、实验与计算",
                    question_type="experiment",
                    count=3,
                    section_total_score=40.0,
                    is_grouped=True,
                    sub_question_count_per_group=3,
                ),
            ],
            base_blueprint_key="tj_senior_physics_unit",
        )
    )

    bundle = reg_src.export_bundle()
    assert isinstance(bundle, dict)
    assert "merged_versions" in bundle
    assert "merged_blueprints" in bundle
    assert "version_overrides" in bundle
    assert "custom_blueprints" in bundle

    # 在全新空 SQLite 实例导入
    db_dst = DatabaseManager(tmp_path / "dst.db")
    db_dst.run_migrations()
    reg_dst = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, db_dst)

    import_stats = reg_dst.import_bundle(bundle)
    assert import_stats["version_overrides"] == 1
    assert import_stats["custom_blueprints"] == 1

    # 验证目标实例精准还原覆写内容
    heping_versions = reg_dst.list_versions(stage="junior", subject="英语", district="heping")
    matched_v = [v for v in heping_versions if v.grade == "7" and v.term == "上册"]
    assert len(matched_v) == 1
    assert matched_v[0].publisher_version == "人教版(实验覆写)"
    assert matched_v[0].edition_year == "2025"

    restored_custom_bp = reg_dst.get_blueprint("custom_roundtrip_physics")
    assert restored_custom_bp.name == "高一物理周测自定义蓝图"
    assert restored_custom_bp.is_custom is True
    assert restored_custom_bp.total_score == 100
    assert restored_custom_bp.sections[2].is_grouped is True


def test_bundle_import_atomicity_and_unmigrated_db_safety(tmp_path: Path) -> None:
    """验证导入配置包校验失败时的事务原子性、merged 视图差量导入以及未迁移库的安全操作。"""
    # 1. 未预先 run_migrations 的空库也能安全执行只读查询与 reset_*
    unmigrated_db = DatabaseManager(tmp_path / "fresh_unmigrated.db")
    reg = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, unmigrated_db)
    assert len(reg.list_versions()) > 0
    assert len(reg.list_blueprints()) > 0
    assert reg.reset_version_overrides() == 0
    assert reg.reset_custom_blueprints() == 0
    with pytest.raises(KeyError):
        reg.get_blueprint("nonexistent_blueprint_id")

    # 2. 混合包中包含合法版本覆写与非法蓝图时，必须整体拒绝且不产生部分落库
    bad_bundle = {
        "version_overrides": [
            {
                "stage": "primary",
                "grade": "4",
                "term": "上册",
                "subject": "数学",
                "publisher_version": "北师大版(测试)",
                "edition_year": "2025",
                "zxx_tag_keywords": ["小学", "数学"],
                "district": "default",
            }
        ],
        "custom_blueprints": [
            {
                "id": "bad_atomic_bp",
                "name": "非法总分蓝图",
                "stage": "primary",
                "subject": "数学",
                "exam_type": "unit",
                "total_score": 100,
                "duration_minutes": 60,
                "difficulty_ratio": {"easy": 0.6, "medium": 0.3, "hard": 0.1},
                "sections": [
                    {"title": "填空", "question_type": "fill_blank", "count": 5, "score_per_question": 10.0}
                ],
            }
        ],
    }
    with pytest.raises(ValueError, match="分值"):
        reg.import_bundle(bad_bundle)
    # 确认没有半写入任何覆写
    assert reg.reset_version_overrides() == 0
    assert reg.reset_custom_blueprints() == 0

    # 3. 仅包含 merged_versions 与 merged_blueprints 的差量导入仍可还原自定义更改
    merged_bundle = reg.export_bundle()
    merged_only_payload = {
        "merged_versions": {
            "nankai": [
                {
                    "stage": "primary",
                    "grade": "3",
                    "term": "下册",
                    "subject": "科学",
                    "publisher_version": "苏教版(南开试点)",
                    "edition_year": "2025",
                    "zxx_tag_keywords": ["小学", "科学", "苏教版"],
                }
            ]
        },
        "merged_blueprints": [
            *merged_bundle["merged_blueprints"],
            {
                "id": "custom_merged_only_bp",
                "name": "仅合并视图导入蓝图",
                "stage": "junior",
                "subject": "物理",
                "exam_type": "unit",
                "total_score": 100,
                "duration_minutes": 45,
                "difficulty_ratio": {"easy": 0.6, "medium": 0.3, "hard": 0.1},
                "sections": [
                    {"title": "一、选择题", "question_type": "single_choice", "count": 10, "score_per_question": 4.0},
                    {"title": "二、实验题", "question_type": "experiment", "count": 3, "section_total_score": 60.0, "is_grouped": True, "sub_question_count_per_group": 3},
                ],
            },
        ],
    }
    stats = reg.import_bundle(merged_only_payload)
    assert stats["version_overrides"] == 1
    assert stats["custom_blueprints"] == 1
    assert reg.get_blueprint("custom_merged_only_bp").is_custom is True
    nankai_sci = [
        v for v in reg.list_versions(stage="primary", subject="科学", district="nankai")
        if v.grade == "3" and v.term == "下册"
    ]
    assert nankai_sci[0].publisher_version == "苏教版(南开试点)"


def test_merged_versions_diff_import_ignores_inherited_district_label(tmp_path: Path) -> None:
    """回归测试：纯基线 export_bundle()['merged_versions'] 差量导入不应误写继承条目，修改 1 条仅落库 1 条。"""
    # 1. 纯出厂基线导出后直接拿 merged_versions 差量导入，所有继承条目与区县基线条目均应视为未变更
    pure_db = DatabaseManager(tmp_path / "pure_baseline.db")
    pure_db.run_migrations()
    pure_reg = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, pure_db)
    pure_bundle = pure_reg.export_bundle()
    assert "binhai" in pure_bundle["merged_versions"]

    dst_clean_db = DatabaseManager(tmp_path / "dst_clean.db")
    dst_clean_db.run_migrations()
    dst_clean_reg = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, dst_clean_db)
    clean_stats = dst_clean_reg.import_bundle({"merged_versions": pure_bundle["merged_versions"]})
    assert clean_stats["version_overrides"] == 0
    assert dst_clean_reg.reset_version_overrides() == 0

    # 2. 仅修改 binhai 下 1 条（例如原本继承自 default 的小学三年级上册数学），仅应落库 1 条覆写
    modified_merged = {
        district: [dict(entry) for entry in entries]
        for district, entries in pure_bundle["merged_versions"].items()
    }
    changed_count = 0
    for item in modified_merged["binhai"]:
        if item["stage"] == "primary" and item["grade"] == "3" and item["term"] == "上册" and item["subject"] == "数学":
            item["publisher_version"] = "北师大版(滨海局部调整)"
            changed_count += 1
    assert changed_count == 1

    dst_one_db = DatabaseManager(tmp_path / "dst_one.db")
    dst_one_db.run_migrations()
    dst_one_reg = TianjinRegistry(VERSIONS_YAML, BLUEPRINTS_YAML, dst_one_db)
    one_stats = dst_one_reg.import_bundle({"merged_versions": modified_merged})
    assert one_stats["version_overrides"] == 1

    binhai_math = [
        v for v in dst_one_reg.list_versions(stage="primary", subject="数学", district="binhai")
        if v.grade == "3" and v.term == "上册"
    ]
    assert len(binhai_math) == 1
    assert binhai_math[0].publisher_version == "北师大版(滨海局部调整)"
    assert binhai_math[0].district == "binhai"

    # 确保 default 区未受污染，且重置精确删掉 1 条
    default_math = [
        v for v in dst_one_reg.list_versions(stage="primary", subject="数学", district="default")
        if v.grade == "3" and v.term == "上册"
    ]
    assert default_math[0].publisher_version == "人教版"
    assert dst_one_reg.reset_version_overrides() == 1


