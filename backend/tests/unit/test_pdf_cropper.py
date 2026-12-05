"""Task P2-3 单元测试：教材 PDF 原图高清框选裁剪引擎（CropBox 与 PdfCropManager）。"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pymupdf
import pytest
import yaml

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import CropBox, DiagramManager, PdfCropManager


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 环境变量，避免宿主机覆盖干扰单测。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _build_test_env(
    tmp_path: Path,
    *,
    crop_dpi: int = 220,
) -> tuple[ConfigLoader, DatabaseManager, Path]:
    """构造测试专用的隔离 ConfigLoader、已迁移 DatabaseManager 与数据目录。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_3_test.db"
    secrets_path = data_dir / "secrets.json"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    yaml_path = tmp_path / "settings.yaml"
    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(data_dir / "exports"),
        },
        "diagram": {
            "crop_dpi": crop_dpi,
        },
    }
    yaml_path.write_text(
        yaml.safe_dump(yaml_payload, allow_unicode=True),
        encoding="utf-8",
    )
    loader = ConfigLoader(yaml_path, db, secrets)
    return loader, db, data_dir


def _create_two_page_sample_pdf(
    pdf_path: Path,
    *,
    page_width: float = 600.0,
    page_height: float = 800.0,
    target_bbox: tuple[float, float, float, float] = (0.20, 0.25, 0.70, 0.65),
) -> Path:
    """生成 2 页真实测试 PDF：第 2 页在指定归一化区域绘制醒目红色/蓝色几何图形。"""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        # 第 1 页：纯白背景 + 常规文本
        page1 = doc.new_page(width=page_width, height=page_height)
        page1.insert_text((72, 96), "LearnEasy Test Textbook Page 1", fontsize=18)

        # 第 2 页：在目标归一化矩形区域绘制醒目彩色图形，外部保持纯白
        page2 = doc.new_page(width=page_width, height=page_height)
        x0 = target_bbox[0] * page_width
        y0 = target_bbox[1] * page_height
        x1 = target_bbox[2] * page_width
        y1 = target_bbox[3] * page_height
        outer_rect = pymupdf.Rect(x0, y0, x1, y1)
        page2.draw_rect(outer_rect, color=(0.85, 0.1, 0.1), fill=(0.92, 0.15, 0.15), width=2.0)

        # 在矩形中心区域再画一个蓝色圆形，便于验证精确框选区域内容
        center = pymupdf.Point((x0 + x1) / 2.0, (y0 + y1) / 2.0)
        radius = min(x1 - x0, y1 - y0) * 0.25
        page2.draw_circle(center, radius, color=(0.1, 0.2, 0.9), fill=(0.15, 0.35, 0.95), width=1.5)

        doc.save(str(pdf_path))
    finally:
        doc.close()
    return pdf_path


def _seed_textbook_and_question(
    db: DatabaseManager,
    pdf_path: Path,
    *,
    textbook_id: str = "tb-crop-001",
    page_count: int = 2,
    question_id: str = "q-crop-001",
) -> None:
    """向测试库插入教材记录、试卷与测试题目记录。"""
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbooks (
                id, title, stage, grade, term, subject, publisher_version, edition_year,
                source_type, file_path, sha256, page_count, toc_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                textbook_id,
                "人教版初中数学七年级上册",
                "junior",
                "7",
                "上册",
                "数学",
                "人教版",
                "2024",
                "local",
                str(pdf_path),
                f"sha256-{textbook_id}-{pdf_path.name}",
                page_count,
                "confirmed",
            ),
        )
        conn.execute(
            """
            INSERT INTO exams (
                id, title, stage, grade, subject, exam_type, total_score, duration_minutes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "exam-crop-001",
                "七年级数学单元测试",
                "junior",
                "7",
                "数学",
                "unit",
                100.0,
                90,
            ),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (
                id, exam_id, section_index, section_title, question_no,
                question_type, score, stem_md, figure_status, figure_hint
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                question_id,
                "exam-crop-001",
                1,
                "一、选择题",
                1,
                "single_choice",
                3.0,
                "如图所示几何图形，判断阴影区域面积占比。",
                "needs_manual_image",
                "请框选教材第 2 页红色矩形框选图",
            ),
        )


def test_pdf_crop_extracts_exact_region_and_persists_crop_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证精确归一化区域裁剪、PNG 魔数与比例校验、figure_assets 入库及题目 figure_status 同步。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, crop_dpi=220)
    pdf_path = _create_two_page_sample_pdf(
        data_dir / "textbooks" / "sample_math.pdf",
        page_width=600.0,
        page_height=800.0,
        target_bbox=(0.20, 0.25, 0.70, 0.65),
    )
    _seed_textbook_and_question(db, pdf_path, textbook_id="tb-001", question_id="q-001")

    cropper = PdfCropManager(loader, db)
    bbox = CropBox(x0=0.20, y0=0.25, x1=0.70, y1=0.65)
    asset = cropper.crop_page_region(
        "tb-001",
        2,
        bbox,
        owner_type="question",
        owner_id="q-001",
        caption="教材第2页几何示意图",
        width_percent=75,
    )

    # 1. 验证基础字段与安全落盘路径
    assert asset["owner_type"] == "question"
    assert asset["owner_id"] == "q-001"
    assert asset["source_type"] == "pdf_crop"
    assert asset["caption"] == "教材第2页几何示意图"
    assert asset["width_percent"] == 75
    assert asset["svg_content"] == ""

    figures_dir = (data_dir / "figures").resolve()
    saved_path = Path(asset["file_path"]).resolve()
    assert saved_path.is_file()
    assert saved_path.parent == figures_dir
    assert saved_path.suffix == ".png"
    raw_bytes = saved_path.read_bytes()
    assert raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    # 2. 使用 PyMuPDF 验证输出 PNG 合法、像素尺寸与选区宽高比及目标区域色彩一致
    with pymupdf.open(str(saved_path)) as img_doc:
        assert img_doc.page_count == 1
    pix = pymupdf.Pixmap(str(saved_path))
    assert pix.width > 0 and pix.height > 0

    expected_pt_w = (0.70 - 0.20) * 600.0  # 300 pt
    expected_pt_h = (0.65 - 0.25) * 800.0  # 320 pt
    expected_ratio = expected_pt_w / expected_pt_h
    actual_ratio = pix.width / pix.height
    assert abs(actual_ratio - expected_ratio) < 0.02

    # 220 DPI 下 300pt 宽度应约为 300 * 220 / 72 ≈ 917 px
    expected_px_w = round(expected_pt_w * 220.0 / 72.0)
    assert abs(pix.width - expected_px_w) <= 2

    # 中心像素应为所绘制的蓝色圆内部，边缘内侧应为红色矩形填充（非空白纯白页）
    center_rgb = pix.pixel(pix.width // 2, pix.height // 2)[:3]
    edge_rgb = pix.pixel(max(10, pix.width // 12), max(10, pix.height // 12))[:3]
    assert center_rgb[2] > 180 and center_rgb[0] < 100
    assert edge_rgb[0] > 180 and edge_rgb[2] < 100

    # 3. 验证 crop_meta_json 完整字段落库
    crop_meta = asset["crop_meta"]
    assert crop_meta["textbook_id"] == "tb-001"
    assert crop_meta["page_no"] == 2
    assert crop_meta["dpi"] == 220
    assert crop_meta["pixel_width"] == pix.width
    assert crop_meta["pixel_height"] == pix.height
    assert crop_meta["bbox"] == pytest.approx({"x0": 0.20, "y0": 0.25, "x1": 0.70, "y1": 0.65})

    with db.connect() as conn:
        fa_row = conn.execute(
            "SELECT * FROM figure_assets WHERE id = ?",
            (asset["id"],),
        ).fetchone()
        assert fa_row is not None
        assert fa_row["source_type"] == "pdf_crop"
        persisted_meta = json.loads(str(fa_row["crop_meta_json"]))
        assert persisted_meta == crop_meta

        # 4. 验证题目 figure_status 已同步更新为 uploaded
        q_row = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?",
            ("q-001",),
        ).fetchone()
        assert q_row is not None
        assert str(q_row["figure_status"]) == "uploaded"

    # 5. 验证与 DiagramManager 查询互通
    listed = DiagramManager(loader, db).list_figures("question", "q-001")
    assert [item["id"] for item in listed] == [asset["id"]]


def test_pdf_crop_rejects_invalid_bbox_and_out_of_bounds_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """钉死 Review Focus #2：非法归一化框、NaN/Inf、过小选区、越界页码与不存在教材均抛中文 ValueError 且磁盘零残留。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, crop_dpi=220)
    pdf_path = _create_two_page_sample_pdf(data_dir / "textbooks" / "guard_test.pdf")
    _seed_textbook_and_question(db, pdf_path, textbook_id="tb-guard", question_id="q-guard")

    cropper = PdfCropManager(loader, db)
    figures_dir = (data_dir / "figures").resolve()

    # 1. CropBox 非法坐标组合必须全部抛出含中文说明的 ValueError
    invalid_boxes: list[tuple[Any, Any, Any, Any]] = [
        (0.5, 0.2, 0.5, 0.8),          # x0 == x1
        (0.7, 0.2, 0.4, 0.8),          # x0 > x1
        (0.2, 0.6, 0.8, 0.6),          # y0 == y1
        (0.2, 0.8, 0.8, 0.3),          # y0 > y1
        (-0.01, 0.2, 0.5, 0.8),        # x0 < 0
        (0.2, -0.1, 0.8, 0.8),         # y0 < 0
        (0.2, 0.2, 1.01, 0.8),         # x1 > 1.0
        (0.2, 0.2, 0.8, 1.0001),       # y1 > 1.0
        (0.3, 0.3, 0.302, 0.6),        # 宽度 0.002 < 0.01
        (0.3, 0.3, 0.6, 0.302),        # 高度 0.002 < 0.01
        (0.1, 0.1, 0.109, 0.5),        # 宽度 0.009 < 0.01
        (float("nan"), 0.2, 0.8, 0.8), # NaN
        (0.2, float("inf"), 0.8, 0.8), # +Inf
        (0.2, 0.2, float("-inf"), 0.8),# -Inf
        (True, 0.2, 0.8, 0.8),         # bool 伪装 float
        (0.2, None, 0.8, 0.8),         # None
    ]
    for coords in invalid_boxes:
        with pytest.raises(ValueError) as exc_info:
            CropBox(x0=coords[0], y0=coords[1], x1=coords[2], y1=coords[3])
        assert any("\u4e00" <= ch <= "\u9fff" for ch in str(exc_info.value))

    valid_bbox = CropBox(x0=0.2, y0=0.2, x1=0.6, y1=0.6)

    # 2. 越界页码（0 / 负数 / page_count + 1 / bool）必须抛出中文 ValueError
    for bad_page in (0, -1, 3, 99, True):
        with pytest.raises(ValueError) as exc_info:
            cropper.crop_page_region(
                "tb-guard",
                bad_page,  # type: ignore[arg-type]
                valid_bbox,
                owner_type="question",
                owner_id="q-guard",
            )
        assert any("\u4e00" <= ch <= "\u9fff" for ch in str(exc_info.value))

    # 3. 不存在的 textbook_id / 空 textbook_id 必须抛出中文 ValueError
    for bad_tb in ("non-existent-tb", "   "):
        with pytest.raises(ValueError) as exc_info:
            cropper.crop_page_region(
                bad_tb,
                1,
                valid_bbox,
                owner_type="question",
                owner_id="q-guard",
            )
        assert any("\u4e00" <= ch <= "\u9fff" for ch in str(exc_info.value))

    # 4. 非法 width_percent / owner_type / owner_id / dpi 均抛中文 ValueError
    for bad_wp in (9, 101, True):
        with pytest.raises(ValueError) as exc_info:
            cropper.crop_page_region(
                "tb-guard",
                1,
                valid_bbox,
                owner_type="question",
                owner_id="q-guard",
                width_percent=bad_wp,  # type: ignore[arg-type]
            )
        assert any("\u4e00" <= ch <= "\u9fff" for ch in str(exc_info.value))

    with pytest.raises(ValueError):
        cropper.crop_page_region(
            "tb-guard",
            1,
            valid_bbox,
            owner_type="invalid_type",  # type: ignore[arg-type]
            owner_id="q-guard",
        )
    with pytest.raises(ValueError):
        cropper.crop_page_region(
            "tb-guard",
            1,
            valid_bbox,
            owner_type="question",
            owner_id="  ",
        )
    for bad_dpi in (0, -100, True):
        with pytest.raises(ValueError):
            cropper.crop_page_region(
                "tb-guard",
                1,
                valid_bbox,
                owner_type="question",
                owner_id="q-guard",
                dpi=bad_dpi,  # type: ignore[arg-type]
            )

    # 5. 物理 PDF 缺失与损坏文件拦截
    missing_pdf = data_dir / "textbooks" / "missing.pdf"
    corrupt_pdf = data_dir / "textbooks" / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"not a valid pdf file content")
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbooks (
                id, title, stage, subject, source_type, file_path, sha256, page_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("tb-missing", "缺失教材", "junior", "数学", "local", str(missing_pdf), "sha-miss", 2),
        )
        conn.execute(
            """
            INSERT INTO textbooks (
                id, title, stage, subject, source_type, file_path, sha256, page_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("tb-corrupt", "损坏教材", "junior", "数学", "local", str(corrupt_pdf), "sha-corrupt", 2),
        )

    with pytest.raises(FileNotFoundError):
        cropper.crop_page_region(
            "tb-missing",
            1,
            valid_bbox,
            owner_type="question",
            owner_id="q-guard",
        )
    with pytest.raises(ValueError):
        cropper.crop_page_region(
            "tb-corrupt",
            1,
            valid_bbox,
            owner_type="question",
            owner_id="q-guard",
        )

    # 6. 验证整个异常测试过程中 figures 目录与 figure_assets 表零残留
    if figures_dir.exists():
        assert list(figures_dir.iterdir()) == []
    with db.connect() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM figure_assets").fetchone()["c"]
        assert int(cnt) == 0


def test_pdf_crop_config_dpi_db_rollback_and_other_owners(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证环境变量覆写 crop_dpi、非题目归属对象落库、精度边界选区及 DB 异常时清理孤儿文件。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, crop_dpi=220)
    pdf_path = _create_two_page_sample_pdf(data_dir / "textbooks" / "env_dpi.pdf")
    _seed_textbook_and_question(db, pdf_path, textbook_id="tb-env", question_id="q-env")

    # 1. 验证 IEEE-754 边界合法选区 (0.11 - 0.1 == 0.009999999999999995) 不被误杀
    edge_box = CropBox(x0=0.1, y0=0.0, x1=0.11, y1=0.01)
    assert edge_box.x1 - edge_box.x0 > 0.009

    # 2. 通过环境变量动态覆写 diagram.crop_dpi=144（严禁硬编码验证）
    monkeypatch.setenv("LEARNEASY_DIAGRAM__CROP_DPI", "144")
    cropper = PdfCropManager(loader, db)
    asset_group = cropper.crop_page_region(
        "tb-env",
        2,
        CropBox(x0=0.20, y0=0.25, x1=0.70, y1=0.65),
        owner_type="question_group",
        owner_id="grp-001",
        caption="题组材料配图",
        width_percent=100,
    )
    assert asset_group["crop_meta"]["dpi"] == 144
    assert asset_group["crop_meta"]["pixel_width"] == round(300.0 * 144.0 / 72.0)

    # 3. 显式传递 dpi 覆写与 knowledge 归属对象，且不改动题目原有 figure_status
    asset_knowledge = cropper.crop_page_region(
        "tb-env",
        2,
        CropBox(x0=0.20, y0=0.25, x1=0.70, y1=0.65),
        owner_type="knowledge",
        owner_id="guide-001",
        width_percent=10,
        dpi=288,
    )
    assert asset_knowledge["crop_meta"]["dpi"] == 288
    assert asset_knowledge["crop_meta"]["pixel_width"] == round(300.0 * 288.0 / 72.0)
    with db.connect() as conn:
        q_status = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?",
            ("q-env",),
        ).fetchone()["figure_status"]
        assert q_status == "needs_manual_image"

    # 4. 模拟数据库落库阶段抛出异常，验证必须清理已原子落盘的孤儿文件
    figures_dir = (data_dir / "figures").resolve()
    files_before = set(figures_dir.iterdir())
    original_connect = db.connect
    calls = 0

    @contextmanager
    def _failing_connect_on_insert() -> Iterator[Any]:
        nonlocal calls
        calls += 1
        with original_connect() as conn:
            if calls >= 2:
                # 第一次 connect 是 fetch_textbook_record，第二次是 INSERT 写库
                raise RuntimeError("模拟 SQLite 写入异常")
            yield conn

    monkeypatch.setattr(db, "connect", _failing_connect_on_insert)
    with pytest.raises(RuntimeError, match="模拟 SQLite 写入异常"):
        cropper.crop_page_region(
            "tb-env",
            2,
            CropBox(x0=0.20, y0=0.25, x1=0.70, y1=0.65),
            owner_type="question",
            owner_id="q-env",
        )

    files_after = set(figures_dir.iterdir())
    assert files_after == files_before
