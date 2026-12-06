"""LearnEasy v2 全链路 API 集成测试（5 大模块 + 双模式二维码 + 手机标错同步 + 拍照讲解 + 错题算法）。"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.api.container import AppContainer
from app.core.config import ConfigLoader
from app.main import create_app


def _make_sample_pdf_bytes() -> bytes:
    doc = pymupdf.open()
    for idx in range(1, 5):
        page = doc.new_page()
        page.insert_text(
            (72, 72),
            f"Unit {idx}: Linear Equations and Fractions. "
            f"Core concept on page {idx}: solving ax + b = c carefully with verification steps. "
            f"Example {idx}: 2x + 3 = 11 gives x = 4. Check 2*4 + 3 = 11.",
            fontsize=11,
        )
    doc.set_toc(
        [
            [1, "第一单元 一元一次方程", 1],
            [2, "1.1 方程的概念", 1],
            [2, "1.2 解一元一次方程", 2],
            [1, "第二单元 分数运算", 3],
        ]
    )
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def _build_test_client(tmp_path: Path) -> tuple[TestClient, AppContainer]:
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        f"""
server:
  host: "0.0.0.0"
  port: 8765
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'test_v2.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "{Path(__file__).resolve().parents[1] / 'app' / 'infra' / 'katex'}"
""",
        encoding="utf-8",
    )
    container = AppContainer(ConfigLoader(config_path=cfg_file))

    # 注入确定性离线 Mock AI 响应（覆盖全链路所有 Prompt 结构）
    async def fake_complete_json(system_prompt: str, user_prompt: str, **kwargs: Any) -> dict[str, Any]:
        if "知识点梳理" in system_prompt:
            return {
                "summary_md": "掌握一元一次方程的核心概念与移项合并同类项。",
                "concepts": [
                    {"key": "kp_eq", "title": "一元一次方程定义", "detail_md": "形如 $ax+b=0(a\\neq 0)$ 的方程。", "importance": "core"}
                ],
                "formulas": [{"name": "移项法则", "formula_md": "$$ax+b=c \\Rightarrow x=\\frac{c-b}{a}$$", "usage_md": "移项要变号"}],
                "mindmap_mermaid": "flowchart TD\n  A[一元一次方程] --> B[概念]\n  A --> C[解法]",
                "pitfalls": [{"title": "移项忘记变号", "wrong_md": "直接平移不改符号", "right_md": "跨等号必须变号"}],
                "examples": [{"title": "例 1", "problem_md": "解方程 $2x+3=11$", "solution_md": "$2x=8 \\Rightarrow x=4$", "takeaway_md": "先移项再系数化1"}],
            }
        if "难点提高" in system_prompt:
            return {
                "models": [{"title": "含参一元一次方程", "difficulty": "hard", "knowledge_point": "移项变号", "pattern_md": "含未知参数 $m$", "key_idea_md": "分类讨论系数是否为 0"}],
                "methods": [{"title": "去分母五步法", "steps_md": "1. 去分母\n2. 去括号", "applicable_md": "分数系数方程"}],
                "traps": [{"title": "漏乘常数项", "trap_md": "只给分数项乘最小公倍数", "avoid_md": "每一项都要同乘"}],
                "multi_solutions": [{"title": "母题", "problem_md": "解 $3(x-1)=6$", "solutions": [{"method_name": "先除后移", "solution_md": "$x-1=2 \\Rightarrow x=3$"}]}],
                "practices": [
                    {
                        "id": "bp_1",
                        "difficulty": "hard",
                        "knowledge_point": "移项变号",
                        "stem_md": "若方程 $3x - 5 = 10$，则 $x$ 的值为？",
                        "options": ["A. 3", "B. 4", "C. 5", "D. 6"],
                        "answer_md": "C",
                        "analysis_md": "$3x = 15 \\Rightarrow x = 5$。",
                        "svg_content": "",
                    }
                ],
            }
        if "命题与审校" in system_prompt:
            return {
                "title": "第一单元测试卷",
                "duration_minutes": 45,
                "questions": [
                    {
                        "section_title": "一、选择题",
                        "question_no": 1,
                        "question_type": "single_choice",
                        "score": 50,
                        "difficulty": "easy",
                        "knowledge_point": "移项变号",
                        "stem_md": "方程 $2x + 3 = 11$ 的解是？",
                        "options": ["A. 2", "B. 3", "C. 4", "D. 5"],
                        "answer_md": "C",
                        "analysis_md": "移项得 $2x=8$，解得 $x=4$。",
                        # 故意注入恶意 script，验证 SVG 消毒器能安全拦截
                        "svg_content": "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><script>alert(1)</script><circle cx='50' cy='50' r='30'/></svg>",
                    },
                    {
                        "section_title": "二、解答题",
                        "question_no": 2,
                        "question_type": "short_answer",
                        "score": 50,
                        "difficulty": "medium",
                        "knowledge_point": "去分母解法",
                        "stem_md": "解方程：$\\frac{x-1}{2} = 3$",
                        "options": [],
                        "answer_md": "$x = 7$",
                        "analysis_md": "两边同乘 2 得 $x-1=6$，移项得 $x=7$。",
                        "svg_content": "",
                    },
                ],
            }
        if "防“背答案”变式" in system_prompt:
            return {
                "knowledge_point": "移项变号",
                "variation_note": "更换系数与常数项，验证移项变号迁移能力",
                "stem_md": "方程 $3x - 4 = 14$ 的解是？",
                "options": ["A. 4", "B. 5", "C. 6", "D. 7"],
                "answer_md": "C",
                "analysis_md": "移项得 $3x=18$，解得 $x=6$。",
                "svg_content": "",
            }
        if "一对一辅导" in system_prompt:
            return {
                "recognized_stem_md": "解方程：$4x - 2 = 10$",
                "subject": "数学",
                "knowledge_point": "移项变号",
                "difficulty": "easy",
                "hints": ["提示1：先把常数项 -2 移到等号右边", "提示2：注意移项要变号"],
                "answer_md": "$x = 3$",
                "analysis_md": "$4x = 12 \\Rightarrow x = 3$。",
                "key_takeaway_md": "移项一定记得改符号。",
            }
        return {
            "page_summary": "本页共检测 2 题，错 1 题。",
            "total_detected": 2,
            "wrong_count": 1,
            "items": [
                {
                    "question_no": "第 1 题",
                    "recognized_stem_md": "计算 $5 + 7$",
                    "student_answer_md": "12",
                    "is_correct": True,
                    "correct_answer_md": "12",
                    "analysis_md": "正确",
                    "knowledge_point": "加法运算",
                    "error_reason": "概念不清",
                },
                {
                    "question_no": "第 2 题",
                    "recognized_stem_md": "解方程 $2x - 6 = 4$",
                    "student_answer_md": "x = -1",
                    "is_correct": False,
                    "correct_answer_md": "x = 5",
                    "analysis_md": "移项未变号导致错误，应为 $2x = 10 \\Rightarrow x = 5$。",
                    "knowledge_point": "移项变号",
                    "error_reason": "计算失误",
                },
            ],
        }

    async def fake_complete(messages: list[dict[str, Any]], **kwargs: Any) -> str:
        return "因为移项跨过等号后，减号必须变为加号。"

    container.ai.complete_json = fake_complete_json  # type: ignore[method-assign]
    container.ai.complete = fake_complete  # type: ignore[method-assign]

    app = create_app(container=container)
    client = TestClient(app)
    client.__enter__()
    return client, container


def test_v2_full_closed_loop(tmp_path: Path) -> None:
    client, container = _build_test_client(tmp_path)
    try:
        # 1. 健康检查与系统设置（验证默认免费 AI 与原生 Gemini 预设存在，且密钥严格脱敏）
        assert client.get("/api/health").json()["status"] == "ok"
        ov = client.get("/api/settings/overview").json()
        provider_ids = {p["id"] for p in ov["ai"]["providers"]}
        assert {"zhipu_free", "gemini_free", "ollama_local", "gemini_paid", "deepseek"}.issubset(provider_ids)

        saved_ai = client.put(
            "/api/settings/ai",
            json={"providers": [{"id": "gemini_free", "api_key": "AIzaSySecretTestKey12345"}]},
        ).json()
        gem = next(p for p in saved_ai["providers"] if p["id"] == "gemini_free")
        assert gem["has_api_key"] is True
        assert "AIzaSySecretTestKey12345" not in str(saved_ai)

        # 2. 多学生档案隔离
        stus = client.get("/api/students").json()["items"]
        assert len(stus) == 1
        stu_a = stus[0]["id"]
        stu_b = client.post("/api/students", json={"name": "二宝", "stage": "primary", "grade": "五年级"}).json()["id"]
        assert stu_a != stu_b

        # 3. 上传本地 PDF 教材 -> 自动读取书签目录树
        pdf_bytes = _make_sample_pdf_bytes()
        book = client.post(
            "/api/textbooks/upload",
            data={"title": "七年级数学上册", "stage": "junior", "grade": "七年级", "subject": "数学"},
            files={"file": ("math7.pdf", pdf_bytes, "application/pdf")},
        ).json()
        assert book["page_count"] == 4
        assert len(book["chapters"]) >= 3
        first_unit_id = book["chapters"][0]["id"]

        # 4. 模块 1：知识点梳理（自动触发按需解析缓存）
        kg = client.post("/api/knowledge/generate", json={"student_id": stu_a, "chapter_id": first_unit_id}).json()["guide"]
        assert kg["concepts"][0]["title"] == "一元一次方程定义"
        kg_upd = client.put(f"/api/knowledge/{kg['id']}/mastery", json={"concept_key": "kp_eq", "status": "mastered"}).json()["guide"]
        assert kg_upd["mastery_map"]["kp_eq"] == "mastered"

        # 5. 模块 2：难点提高 + 变式题一键入错题本
        bg = client.post("/api/breakthrough/generate", json={"student_id": stu_a, "chapter_id": first_unit_id}).json()["guide"]
        assert len(bg["practices"]) == 1
        m_from_bt = client.post(
            f"/api/breakthrough/{bg['id']}/practices/bp_1/to-mistake",
            json={"error_reason": "思路卡壳"},
        ).json()["mistake"]
        assert m_from_bt["source_type"] == "breakthrough"

        # 6. 模块 3：智能组卷 + SVG 消毒 + 双模式二维码 + 手机 H5 标错同步
        exam = client.post(
            "/api/exams/generate",
            json={
                "student_id": stu_a,
                "textbook_id": book["id"],
                "exam_type": "unit",
                "chapter_ids": [first_unit_id],
                "qr_mode": "both",
            },
        ).json()["exam"]
        assert exam["exam_type"] == "unit"
        assert len(exam["questions"]) == 2
        # 验证恶意 script 已被消毒剔除（拒绝含 script 的 SVG）
        assert "<script" not in (exam["questions"][0]["svg_content"] or "").lower()
        assert "<svg" in exam["qr"]["lan_qr_svg"]
        assert "<svg" in exam["qr"]["offline_qr_svg"]
        assert exam["share_token"] in exam["qr"]["mobile_url"]

        # 模拟手机扫码访问解析页并一键标错回传电脑错题本
        mob = client.get(f"/api/mobile/exams/{exam['share_token']}").json()["exam"]
        q1_id = mob["questions"][0]["id"]
        marked = client.post(
            f"/api/mobile/exams/{exam['share_token']}/questions/{q1_id}/wrong",
            json={"is_wrong": True, "error_reason": "计算失误"},
        ).json()
        assert marked["mistake"]["source_type"] == "exam_mobile"
        mistake_id = marked["mistake"]["id"]

        # 验证学生 B 档案严格隔离（看不到学生 A 的错题）
        assert client.get(f"/api/mistakes?student_id={stu_b}").json()["items"] == []

        # 7. 模块 4：FSRS 复习 -> 触发变式验证门禁 -> AI 变式过关晋升已掌握
        r1 = client.post(f"/api/mistakes/{mistake_id}/review", json={"rating": 3, "review_mode": "original"}).json()
        assert r1["schedule"]["state"] == "review"
        r2 = client.post(f"/api/mistakes/{mistake_id}/review", json={"rating": 3, "review_mode": "original"}).json()
        assert r2["schedule"]["state"] == "variant_check"
        assert r2["schedule"]["requires_variant_check"] is True

        var_res = client.post(f"/api/mistakes/{mistake_id}/variant", json={"force": False}).json()["variant"]
        assert "3x - 4 = 14" in var_res["stem_md"]
        r3 = client.post(f"/api/mistakes/{mistake_id}/review", json={"rating": 3, "review_mode": "variant"}).json()
        assert r3["schedule"]["state"] == "mastered"

        # 8. 全局拍照讲解：手机扫码传图 + 单题讲解 + 多轮追问 + 整页批改入库
        ps = client.post("/api/photo/sessions", json={"student_id": stu_a, "textbook_id": book["id"], "mode": "single"}).json()["session"]
        assert "<svg" in ps["mobile_snap_qr_svg"]
        mob_up = client.post(
            f"/api/mobile/snap/{ps['session_token']}/upload",
            data={"mode": "single", "auto_analyze": "true"},
            files={"file": ("q.jpg", b"\xff\xd8\xff\xe0fakejpgdata", "image/jpeg")},
        ).json()["session"]
        assert mob_up["status"] == "done"
        assert len(mob_up["result"]["hints"]) == 2

        chatted = client.post(f"/api/photo/sessions/{ps['id']}/chat", json={"message": "为什么移项变号？"}).json()["session"]
        assert len(chatted["chat_history"]) == 2

        saved_from_photo = client.post(f"/api/photo/sessions/{ps['id']}/to-mistakes", json={"error_reason": "概念不清"}).json()
        assert saved_from_photo["count"] == 1

        # 9. 智慧教育平台一键 Chrome 登录接口回归校验（确保 locked_fields 与 resolve_config_relative_path 兼容不报 500）
        login_st = client.get("/api/settings/zxx/browser-login/status")
        assert login_st.status_code == 200
        assert login_st.json()["status"] == "idle"
        start_resp = client.post("/api/settings/zxx/browser-login/start")
        # 沙箱/无桌面环境下应优雅返回 400（提示原因），绝不抛 AttributeError/TypeError 500
        assert start_resp.status_code in (200, 400)
    finally:
        client.__exit__(None, None, None)
