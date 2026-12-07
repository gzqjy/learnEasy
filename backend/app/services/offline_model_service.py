"""离线小模型运行模式 + 基于教材与本地已核验内容的 SFT 语料自动蒸馏与 LoRA/GGUF 微调工具链。

核心能力：
1. 一键切换「100% 离线本地模式」（自动路由至本机 Ollama 4B-8B 模型、保留云端配置备份可随时一键切回）；
2. 自动探查本机离线就绪度（Ollama 运行状态与已装模型、RapidOCR 本机离线识图、参数化学科插图引擎、本机训练算力识别）；
3. 从已入库教材原文、知识点梳理、难点提高、高质量试卷与已核验插图自动蒸馏 ChatML SFT 语料（train.jsonl / valid.jsonl）；
4. 自动生成三套开箱即用 LoRA 微调与 GGUF 导出脚本：
   - Mac Apple Silicon (MLX-LM)：`train_mlx_mac.sh`
   - Windows/Linux NVIDIA 独显 (Unsloth)：`train_unsloth_cuda.py`
   - 无独显免费云算力 (Google Colab T4)：`LearnEasy_Colab_LoRA_Train.ipynb`
   以及 `Modelfile` 与完整中文说明，打包为可一键下载的 `.zip`。
"""

from __future__ import annotations

import json
import platform
import random
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

from app.ai.prompts import (
    BREAKTHROUGH_GUIDE_SYSTEM,
    EXAM_GENERATION_SYSTEM,
    KNOWLEDGE_GUIDE_SYSTEM,
    SVG_FIGURE_BACKFILL_SYSTEM,
)
from app.ai.service import AIService
from app.core.config import ConfigLoader, build_clean_subprocess_env
from app.core.database import DatabaseManager
from app.infra.offline_ocr import get_offline_ocr_info
from app.infra.ollama_manager import OllamaProcessManager, is_ollama_selected
from app.infra.parametric_diagrams import SUPPORTED_DIAGRAM_TYPES
from app.services.textbook_service import compact_chapter_md, normalize_grade

_CLOUD_BACKUP_KEY = "cloud_ai_routing_backup"
_LAST_EXPORT_KEY = "offline_training_last_export"


def _detect_training_hardware() -> dict[str, Any]:
    sys_name = platform.system()
    arch = platform.machine().lower()
    has_nvidia = False
    gpu_name = ""
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                env=build_clean_subprocess_env(),
                timeout=3,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            if out:
                has_nvidia = True
                gpu_name = out.splitlines()[0].strip()
        except Exception:
            pass

    if sys_name == "Darwin" and ("arm" in arch or "aarch64" in arch):
        recommended = "mlx_mac"
        desc = "检测到 Apple Silicon Mac，推荐直接使用本机 MLX-LM 一键微调 4B/7B LoRA"
    elif has_nvidia:
        recommended = "unsloth_cuda"
        desc = f"检测到 NVIDIA 显卡（{gpu_name}），推荐直接使用本机 Unsloth 4-bit QLoRA 微调"
    else:
        recommended = "colab_free"
        desc = "当前机器无独立 GPU，推荐将导出数据包上传至 Google Colab 免费 T4 GPU 运行附带 Notebook 一键微调并下载 GGUF"

    return {
        "os": sys_name,
        "arch": arch,
        "has_nvidia": has_nvidia,
        "gpu_name": gpu_name,
        "recommended_backend": recommended,
        "recommendation": desc,
    }


class OfflineModelService:
    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        ai: AIService,
        *,
        ollama_manager: OllamaProcessManager | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._ai = ai
        if ollama_manager is None:
            data_dir = config_loader.resolve_path(config_loader.load().paths.data_dir)
            self._ollama_manager = OllamaProcessManager(data_dir)
        else:
            self._ollama_manager = ollama_manager

    async def reconcile_ollama_lifecycle(self, ai_state: dict[str, Any] | None = None) -> dict[str, Any]:
        """根据当前 AI 路由配置自动对齐 Ollama 启停状态：选用即开启，未选即关闭。"""
        state = ai_state if ai_state is not None else self._ai.get_config_state()
        return await self._ollama_manager.reconcile(state)

    def _training_root(self) -> Path:
        settings = self._config_loader.load()
        base = self._config_loader.resolve_path(settings.paths.exports_dir) / "offline_training"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def get_corpus_stats(self, *, grade: str | None = None) -> dict[str, int]:
        self._db.run_migrations()
        target_grade = normalize_grade(grade) if grade else ""
        with self._db.connect() as conn:
            books = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, title, subject, grade FROM textbooks").fetchall()
            }
            valid_tb_ids = (
                {
                    bid
                    for bid, b in books.items()
                    if (normalize_grade(b.get("grade")) or normalize_grade(b.get("title"))) == target_grade
                }
                if target_grade
                else set(books.keys())
            )

            kg_rows = conn.execute("SELECT id, textbook_id, concepts_json, examples_json FROM knowledge_guides").fetchall()
            bg_rows = conn.execute(
                "SELECT id, textbook_id, models_json, multi_solutions_json, practices_json FROM breakthrough_guides"
            ).fetchall()
            ex_rows = conn.execute("SELECT id, textbook_id FROM exams").fetchall()
            q_rows = conn.execute(
                "SELECT q.exam_id, e.textbook_id, q.svg_content FROM exam_questions q JOIN exams e ON e.id = q.exam_id WHERE TRIM(COALESCE(q.svg_content, '')) != ''"
            ).fetchall()

        kg_cnt = 0
        bg_cnt = 0
        ex_cnt = 0
        svg_cnt = 0
        for r in kg_rows:
            if target_grade and r["textbook_id"] not in valid_tb_ids:
                continue
            kg_cnt += 1
            for col in ("concepts_json", "examples_json"):
                try:
                    arr = json.loads(r[col] or "[]")
                    svg_cnt += sum(1 for x in arr if isinstance(x, dict) and str(x.get("svg_content") or "").strip())
                except Exception:
                    pass
        for r in bg_rows:
            if target_grade and r["textbook_id"] not in valid_tb_ids:
                continue
            bg_cnt += 1
            for col in ("models_json", "multi_solutions_json", "practices_json"):
                try:
                    arr = json.loads(r[col] or "[]")
                    svg_cnt += sum(1 for x in arr if isinstance(x, dict) and str(x.get("svg_content") or "").strip())
                except Exception:
                    pass
        for r in ex_rows:
            if target_grade and r["textbook_id"] not in valid_tb_ids:
                continue
            ex_cnt += 1
        for r in q_rows:
            if target_grade and r["textbook_id"] not in valid_tb_ids:
                continue
            svg_cnt += 1

        return {
            "textbooks": len(valid_tb_ids),
            "knowledge_guides": kg_cnt,
            "breakthrough_guides": bg_cnt,
            "exams": ex_cnt,
            "verified_svgs": svg_cnt,
            "estimated_samples": kg_cnt + bg_cnt + ex_cnt + svg_cnt,
        }

    async def get_offline_status(self, *, grade: str | None = None) -> dict[str, Any]:
        ai_state = self._ai.get_config_state()
        ollama_prov = next((p for p in ai_state.get("providers") or [] if p.get("id") == "ollama_local"), None)
        ollama_url = str((ollama_prov or {}).get("base_url") or "http://127.0.0.1:11434")
        ollama_probe = await self._ai.detect_ollama(ollama_url)
        offline_active = (
            str(ai_state.get("active_text_provider") or "").lower() == "ollama_local"
            and str(ai_state.get("active_vision_provider") or "").lower() == "ollama_local"
            and str(ai_state.get("active_strong_provider") or "ollama_local").lower() == "ollama_local"
        )
        ollama_selected = is_ollama_selected(ai_state)
        ollama_lifecycle = self._ollama_manager.get_lifecycle_summary(ai_state)
        last_export = self._db.get_setting(_LAST_EXPORT_KEY) or {}
        if isinstance(last_export, dict) and last_export.get("zip_path"):
            last_export["zip_exists"] = Path(str(last_export["zip_path"])).is_file()

        return {
            "offline_mode_active": offline_active,
            "ollama": {
                "base_url": ollama_url,
                "reachable": bool(ollama_probe.get("available")),
                "selected": ollama_selected,
                "lifecycle": ollama_lifecycle,
                "models": ollama_probe.get("models") or [],
                "text_model": str((ollama_prov or {}).get("text_model") or "qwen2.5:3b"),
                "vision_model": str((ollama_prov or {}).get("vision_model") or "qwen2.5vl:3b"),
                "strong_model": str((ollama_prov or {}).get("strong_model") or "qwen2.5:3b"),
            },
            "offline_ocr": get_offline_ocr_info(),
            "parametric_diagrams": {
                "enabled": True,
                "count": len(SUPPORTED_DIAGRAM_TYPES),
                "types": list(SUPPORTED_DIAGRAM_TYPES),
            },
            "hardware": _detect_training_hardware(),
            "corpus": self.get_corpus_stats(grade=grade),
            "last_export": last_export if isinstance(last_export, dict) else {},
        }

    async def toggle_offline_mode(
        self,
        *,
        enabled: bool,
        base_url: str | None = None,
        text_model: str | None = None,
        vision_model: str | None = None,
    ) -> dict[str, Any]:
        """一键开启或关闭 100% 离线本地模型模式（开启前自动备份云端路由，关闭时无损恢复）。"""
        cur = self._ai.get_config_state()
        if enabled:
            if str(cur.get("active_text_provider") or "").lower() != "ollama_local":
                self._db.set_setting(
                    _CLOUD_BACKUP_KEY,
                    {
                        "active_text_provider": cur.get("active_text_provider") or "",
                        "active_vision_provider": cur.get("active_vision_provider") or "",
                        "active_strong_provider": cur.get("active_strong_provider") or "",
                        "fallback_provider": cur.get("fallback_provider") or "",
                    },
                )
            ollama_prov = next((p for p in cur.get("providers") or [] if p.get("id") == "ollama_local"), {})
            eff_url = (base_url or str(ollama_prov.get("base_url") or "http://127.0.0.1:11434")).strip()
            # 选用 Ollama 离线模式前先按需拉起本机服务，再探测已安装模型
            await self._ollama_manager.ensure_started(eff_url)
            probe = await self._ai.detect_ollama(eff_url)
            installed = list(probe.get("models") or [])

            pick_text = (text_model or "").strip() or str(ollama_prov.get("text_model") or "").strip()
            if not pick_text or (installed and pick_text not in installed):
                pick_text = next((m for m in installed if "learneasy" in m.lower()), "") or (
                    installed[0] if installed else "qwen2.5:3b"
                )
            pick_vis = (vision_model or "").strip() or str(ollama_prov.get("vision_model") or "").strip()
            if not pick_vis or (installed and pick_vis not in installed):
                pick_vis = next(
                    (m for m in installed if any(k in m.lower() for k in ("vl", "vision", "gemma3", "gemma-3", "minicpm"))),
                    pick_text,
                )

            saved_state = self._ai.save_config(
                {
                    "active_text_provider": "ollama_local",
                    "active_vision_provider": "ollama_local",
                    "active_strong_provider": "ollama_local",
                    "fallback_provider": "",
                    "providers": [
                        {
                            "id": "ollama_local",
                            "base_url": eff_url,
                            "text_model": pick_text,
                            "vision_model": pick_vis,
                            "strong_model": pick_text,
                            "enabled": True,
                        }
                    ],
                }
            )
            await self.reconcile_ollama_lifecycle(saved_state)
        else:
            backup = self._db.get_setting(_CLOUD_BACKUP_KEY)
            if isinstance(backup, dict) and backup.get("active_text_provider"):
                saved_state = self._ai.save_config(
                    {
                        "active_text_provider": backup.get("active_text_provider"),
                        "active_vision_provider": backup.get("active_vision_provider"),
                        "active_strong_provider": backup.get("active_strong_provider", ""),
                        "fallback_provider": backup.get("fallback_provider", ""),
                    }
                )
            else:
                saved_state = self._ai.save_config(
                    {
                        "active_text_provider": "gemini_free",
                        "active_vision_provider": "gemini_free",
                        "active_strong_provider": "",
                        "fallback_provider": "zhipu_free",
                    }
                )
            # 切回在线云端且未选用 Ollama 时立即自动关闭本机 Ollama 释放内存
            await self.reconcile_ollama_lifecycle(saved_state)
        return await self.get_offline_status()

    # ---------- 教材与本地已核验内容 SFT 语料自动蒸馏 + 微调套件导出 ----------

    def export_training_bundle(
        self,
        *,
        grade: str | None = None,
        base_model: str = "Qwen/Qwen2.5-7B-Instruct",
        model_name: str = "learneasy-k12",
    ) -> dict[str, Any]:
        """从本地数据库自动蒸馏教材/讲义/试卷/已核验 SVG 为 ChatML JSONL，并生成 MLX / Unsloth / Colab 微调脚本与 Zip 包。"""
        self._db.run_migrations()
        target_grade = normalize_grade(grade) if grade else ""
        samples: list[dict[str, Any]] = []
        breakdown = {"knowledge": 0, "breakthrough": 0, "exam": 0, "figure": 0}

        with self._db.connect() as conn:
            books = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, title, subject, grade FROM textbooks").fetchall()
            }
            chapters = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, textbook_id, title, start_page, end_page FROM textbook_chapters").fetchall()
            }
            # 预先按 (textbook_id, page_no) 加载已解析教材原文页，用于构造真实教材输入上下文
            pages_by_tb: dict[str, dict[int, str]] = {}
            for pr in conn.execute("SELECT textbook_id, page_no, markdown_content FROM parsed_pages").fetchall():
                pages_by_tb.setdefault(pr["textbook_id"], {})[int(pr["page_no"])] = str(pr["markdown_content"] or "")

            def _ch_md(tb_id: str, ch_id: str) -> str:
                ch = chapters.get(ch_id) or {}
                sp = int(ch.get("start_page") or 1)
                ep = int(ch.get("end_page") or sp)
                pmap = pages_by_tb.get(tb_id) or {}
                chunks = [pmap[p] for p in range(sp, ep + 1) if p in pmap and pmap[p].strip()]
                return compact_chapter_md("\n\n".join(chunks), max_chars=4500)

            def _grade_ok(tb_id: str) -> bool:
                if not target_grade:
                    return True
                b = books.get(tb_id) or {}
                return (normalize_grade(b.get("grade")) or normalize_grade(b.get("title"))) == target_grade

            # 1) 知识点梳理样本
            seen_kg_ch: set[str] = set()
            for r in conn.execute("SELECT * FROM knowledge_guides ORDER BY updated_at DESC").fetchall():
                if not _grade_ok(r["textbook_id"]) or r["chapter_id"] in seen_kg_ch:
                    continue
                seen_kg_ch.add(r["chapter_id"])
                bk = books.get(r["textbook_id"]) or {}
                ch = chapters.get(r["chapter_id"]) or {}
                src_md = _ch_md(r["textbook_id"], r["chapter_id"])
                if not src_md:
                    continue
                concepts = json.loads(r["concepts_json"] or "[]")
                examples = json.loads(r["examples_json"] or "[]")
                out_obj = {
                    "summary_md": r["summary_md"] or "",
                    "concepts": concepts,
                    "formulas": json.loads(r["formulas_json"] or "[]"),
                    "mindmap_mermaid": r["mindmap_mermaid"] or "",
                    "pitfalls": json.loads(r["pitfalls_json"] or "[]"),
                    "examples": examples,
                }
                samples.append(
                    {
                        "task": "knowledge_guide",
                        "messages": [
                            {"role": "system", "content": KNOWLEDGE_GUIDE_SYSTEM},
                            {
                                "role": "user",
                                "content": f"教材：《{bk.get('title', '')}》（学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}）\n章节：{ch.get('title', r['title'])}\n\n【教材原文】\n{src_md}",
                            },
                            {"role": "assistant", "content": json.dumps(out_obj, ensure_ascii=False)},
                        ],
                    }
                )
                breakdown["knowledge"] += 1
                # 顺手提取高质量知识点/例题 SVG
                for idx, it in enumerate(concepts + examples):
                    svg = str(it.get("svg_content") or "").strip() if isinstance(it, dict) else ""
                    if svg and "<svg" in svg.lower():
                        stem = str(it.get("detail_md") or it.get("problem_md") or it.get("title") or "").strip()
                        if stem:
                            samples.append(
                                {
                                    "task": "figure_svg",
                                    "messages": [
                                        {"role": "system", "content": SVG_FIGURE_BACKFILL_SYSTEM},
                                        {
                                            "role": "user",
                                            "content": f"学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}\n请为以下知识点/例题绘制精准静态 SVG：\n{stem[:600]}",
                                        },
                                        {"role": "assistant", "content": json.dumps({"figures": [{"id": f"fig_{idx}", "svg_content": svg}]}, ensure_ascii=False)},
                                    ],
                                }
                            )
                            breakdown["figure"] += 1

            # 2) 难点提高样本
            seen_bg_ch: set[str] = set()
            for r in conn.execute("SELECT * FROM breakthrough_guides ORDER BY updated_at DESC").fetchall():
                if not _grade_ok(r["textbook_id"]) or r["chapter_id"] in seen_bg_ch:
                    continue
                seen_bg_ch.add(r["chapter_id"])
                bk = books.get(r["textbook_id"]) or {}
                ch = chapters.get(r["chapter_id"]) or {}
                src_md = _ch_md(r["textbook_id"], r["chapter_id"])
                if not src_md:
                    continue
                models = json.loads(r["models_json"] or "[]")
                multi = json.loads(r["multi_solutions_json"] or "[]")
                practices = json.loads(r["practices_json"] or "[]")
                out_obj = {
                    "models": models,
                    "methods": json.loads(r["methods_json"] or "[]"),
                    "traps": json.loads(r["traps_json"] or "[]"),
                    "multi_solutions": multi,
                    "practices": practices,
                }
                samples.append(
                    {
                        "task": "breakthrough_guide",
                        "messages": [
                            {"role": "system", "content": BREAKTHROUGH_GUIDE_SYSTEM},
                            {
                                "role": "user",
                                "content": f"教材：《{bk.get('title', '')}》（学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}）\n章节：{ch.get('title', r['title'])}\n\n【教材原文】\n{src_md}",
                            },
                            {"role": "assistant", "content": json.dumps(out_obj, ensure_ascii=False)},
                        ],
                    }
                )
                breakdown["breakthrough"] += 1
                for idx, it in enumerate(models + multi + practices):
                    svg = str(it.get("svg_content") or "").strip() if isinstance(it, dict) else ""
                    if svg and "<svg" in svg.lower():
                        stem = str(it.get("stem_md") or it.get("problem_md") or it.get("pattern_md") or "").strip()
                        if stem:
                            samples.append(
                                {
                                    "task": "figure_svg",
                                    "messages": [
                                        {"role": "system", "content": SVG_FIGURE_BACKFILL_SYSTEM},
                                        {
                                            "role": "user",
                                            "content": f"学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}\n请为以下重难点/变式题绘制精准静态 SVG：\n{stem[:600]}",
                                        },
                                        {"role": "assistant", "content": json.dumps({"figures": [{"id": f"bf_{idx}", "svg_content": svg}]}, ensure_ascii=False)},
                                    ],
                                }
                            )
                            breakdown["figure"] += 1

            # 3) 组卷样本 + 已视觉核验试卷 SVG 样本
            for ex in conn.execute("SELECT * FROM exams ORDER BY created_at DESC").fetchall():
                if not _grade_ok(ex["textbook_id"]):
                    continue
                bk = books.get(ex["textbook_id"]) or {}
                qs = conn.execute(
                    "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY sort_order ASC, question_no ASC",
                    (ex["id"],),
                ).fetchall()
                if not qs:
                    continue
                q_list = []
                for q in qs:
                    svg = str(q["svg_content"] or "").strip()
                    opts = json.loads(q["options_json"] or "[]")
                    q_list.append(
                        {
                            "section_title": q["section_title"],
                            "question_no": q["question_no"],
                            "question_type": q["question_type"],
                            "score": q["score"],
                            "difficulty": q["difficulty"],
                            "knowledge_point": q["knowledge_point"],
                            "stem_md": q["stem_md"],
                            "options": opts,
                            "answer_md": q["answer_md"],
                            "analysis_md": q["analysis_md"],
                            "svg_content": svg,
                        }
                    )
                    if svg and "<svg" in svg.lower():
                        samples.append(
                            {
                                "task": "figure_svg",
                                "messages": [
                                    {"role": "system", "content": SVG_FIGURE_BACKFILL_SYSTEM},
                                    {
                                        "role": "user",
                                        "content": f"学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}\n请为以下试题绘制教科书级精准静态 SVG：\n{q['stem_md'][:700]}",
                                    },
                                    {"role": "assistant", "content": json.dumps({"figures": [{"id": q["id"], "svg_content": svg}]}, ensure_ascii=False)},
                                ],
                            }
                        )
                        breakdown["figure"] += 1

                ch_ids = json.loads(ex["chapter_ids_json"] or "[]")
                ch_titles = [chapters[cid]["title"] for cid in ch_ids if cid in chapters]
                samples.append(
                    {
                        "task": "exam_generate",
                        "messages": [
                            {"role": "system", "content": EXAM_GENERATION_SYSTEM},
                            {
                                "role": "user",
                                "content": f"教材：《{bk.get('title', '')}》（学科：{bk.get('subject', '')}，年级：{bk.get('grade', '')}）\n考查范围：{'、'.join(ch_titles) or ex['title']}\n目标题量：{len(q_list)} 题，难度：{ex['difficulty']}",
                            },
                            {
                                "role": "assistant",
                                "content": json.dumps(
                                    {
                                        "title": ex["title"],
                                        "duration_minutes": ex["duration_minutes"],
                                        "questions": q_list,
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        ],
                    }
                )
                breakdown["exam"] += 1

        # 确定性洗牌并切分 90% train / 10% valid
        rng = random.Random(42)
        rng.shuffle(samples)
        val_n = max(1, len(samples) // 10) if len(samples) >= 4 else 0
        valid_samples = samples[:val_n]
        train_samples = samples[val_n:] if val_n else samples

        ts = time.strftime("%Y%m%d_%H%M%S")
        bundle_dir = self._training_root() / f"learneasy_sft_{ts}"
        data_dir = bundle_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)

        def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
            with path.open("w", encoding="utf-8") as fh:
                for row in rows:
                    fh.write(json.dumps({"messages": row["messages"]}, ensure_ascii=False) + "\n")

        _write_jsonl(data_dir / "train.jsonl", train_samples)
        _write_jsonl(data_dir / "valid.jsonl", valid_samples or train_samples[:1])

        # 生成 4 个即用型微调与部署文件
        self._write_training_scripts(bundle_dir, base_model=base_model, model_name=model_name)

        zip_path = self._training_root() / f"learneasy_offline_model_kit_{ts}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(bundle_dir.rglob("*")):
                if p.is_file():
                    zf.write(p, arcname=str(p.relative_to(bundle_dir)))

        meta = {
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "grade_filter": target_grade,
            "base_model": base_model,
            "model_name": model_name,
            "total_samples": len(samples),
            "train_samples": len(train_samples),
            "valid_samples": len(valid_samples),
            "breakdown": breakdown,
            "bundle_dir": str(bundle_dir),
            "zip_path": str(zip_path),
            "zip_name": zip_path.name,
            "zip_size_bytes": zip_path.stat().st_size,
        }
        self._db.set_setting(_LAST_EXPORT_KEY, meta)
        return meta

    def get_latest_zip_path(self) -> Path:
        meta = self._db.get_setting(_LAST_EXPORT_KEY)
        if not isinstance(meta, dict) or not meta.get("zip_path"):
            raise FileNotFoundError("尚未导出离线模型微调包，请先点击「自动蒸馏并导出微调包」")
        p = Path(str(meta["zip_path"]))
        if not p.is_file():
            raise FileNotFoundError("最近一次导出的微调压缩包已不存在，请重新导出")
        return p

    @staticmethod
    def _write_training_scripts(bundle_dir: Path, *, base_model: str, model_name: str) -> None:
        mlx_model = "mlx-community/Qwen2.5-7B-Instruct-4bit" if "7B" in base_model else "mlx-community/Qwen2.5-3B-Instruct-4bit"

        (bundle_dir / "Modelfile").write_text(
            f"""FROM ./{model_name}-q4_k_m.gguf
PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER num_ctx 8192
SYSTEM "你是 LearnEasy K-12 教材教研与出题专家，严格输出合法 JSON 与精准学科内容。"
""",
            encoding="utf-8",
        )

        (bundle_dir / "train_mlx_mac.sh").write_text(
            f"""#!/usr/bin/env bash
# Apple Silicon Mac (M1/M2/M3/M4 16GB+) 一键本机 LoRA 微调并导入 Ollama
set -euo pipefail
python3 -m pip install -U mlx-lm
mlx_lm.lora --model "{mlx_model}" --train --data ./data --iters 400 --batch-size 2 --learning-rate 1e-4 --adapter-path ./adapters
mlx_lm.fuse --model "{mlx_model}" --adapter-path ./adapters --save-path ./fused_model --de-quantize
echo "融合完成，请使用 llama.cpp convert_hf_to_gguf.py 转 Q4_K_M GGUF 后执行："
echo "  ollama create {model_name} -f Modelfile"
""",
            encoding="utf-8",
        )

        (bundle_dir / "train_unsloth_cuda.py").write_text(
            f'''"""Windows / Linux NVIDIA 显卡（8GB+ 显存）一键 4-bit QLoRA 微调并导出 GGUF (Q4_K_M)。
安装依赖: pip install "unsloth[colab-new]" trl datasets
运行: python train_unsloth_cuda.py
导入 Ollama: ollama create {model_name} -f Modelfile
"""
from datasets import load_dataset
from trl import SFTTrainer
from transformers import TrainingArguments
from unsloth import FastLanguageModel

BASE_MODEL = "{base_model}"
MODEL_NAME = "{model_name}"

model, tokenizer = FastLanguageModel.from_pretrained(
    model_name=BASE_MODEL,
    max_seq_length=4096,
    dtype=None,
    load_in_4bit=True,
)
model = FastLanguageModel.get_peft_model(
    model,
    r=16,
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    lora_alpha=16,
    lora_dropout=0,
    bias="none",
)

ds = load_dataset("json", data_files={{"train": "data/train.jsonl", "validation": "data/valid.jsonl"}})

def fmt(batch):
    texts = [tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=False) for m in batch["messages"]]
    return {{"text": texts}}

ds = ds.map(fmt, batched=True)
trainer = SFTTrainer(
    model=model,
    tokenizer=tokenizer,
    train_dataset=ds["train"],
    eval_dataset=ds["validation"],
    dataset_text_field="text",
    max_seq_length=4096,
    args=TrainingArguments(
        output_dir="./outputs",
        per_device_train_batch_size=2,
        gradient_accumulation_steps=4,
        num_train_epochs=2,
        learning_rate=2e-4,
        fp16=True,
        logging_steps=10,
        save_strategy="no",
    ),
)
trainer.train()
model.save_pretrained_gguf("./gguf_out", tokenizer, quantization_method="q4_k_m")
print(f"GGUF 导出完成！将 gguf 重命名为 {{MODEL_NAME}}-q4_k_m.gguf 后执行: ollama create {{MODEL_NAME}} -f Modelfile")
''',
            encoding="utf-8",
        )

        # 生成标准 Google Colab 免费 T4 GPU Notebook（无本地显卡也可 15 分钟微调完下载 GGUF！）
        colab_nb = {
            "nbformat": 4,
            "nbformat_minor": 0,
            "metadata": {
                "colab": {"name": "LearnEasy_Colab_LoRA_Train.ipynb", "provenance": []},
                "kernelspec": {"name": "python3", "display_name": "Python 3"},
                "accelerator": "GPU",
            },
            "cells": [
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": [
                        f"# LearnEasy 专属教材小模型一键微调（免费 Colab T4 GPU）\n\n",
                        "1. 点击上方「代码执行程序 → 更改运行时类型 → T4 GPU」。\n",
                        "2. 将解压后的 `data/train.jsonl` 与 `data/valid.jsonl` 上传到 Colab 左侧 `data/` 目录。\n",
                        "3. 依次运行下方单元格，约 10-20 分钟即可自动产出 `q4_k_m.gguf` 下载回本机导入 Ollama 彻底离线使用！\n",
                    ],
                },
                {
                    "cell_type": "code",
                    "execution_count": None,
                    "metadata": {},
                    "outputs": [],
                    "source": ["!pip install -q unsloth trl datasets\n"],
                },
                {
                    "cell_type": "code",
                    "execution_count": None,
                    "metadata": {},
                    "outputs": [],
                    "source": [
                        f'BASE_MODEL = "{base_model}"\n',
                        f'MODEL_NAME = "{model_name}"\n',
                        "from datasets import load_dataset\n",
                        "from trl import SFTTrainer\n",
                        "from transformers import TrainingArguments\n",
                        "from unsloth import FastLanguageModel\n\n",
                        "model, tokenizer = FastLanguageModel.from_pretrained(BASE_MODEL, max_seq_length=4096, load_in_4bit=True)\n",
                        "model = FastLanguageModel.get_peft_model(model, r=16, lora_alpha=16, target_modules=['q_proj','k_proj','v_proj','o_proj','gate_proj','up_proj','down_proj'])\n",
                        "ds = load_dataset('json', data_files={'train': 'data/train.jsonl', 'validation': 'data/valid.jsonl'})\n",
                        "ds = ds.map(lambda b: {'text': [tokenizer.apply_chat_template(m, tokenize=False) for m in b['messages']]}, batched=True)\n",
                        "trainer = SFTTrainer(model=model, tokenizer=tokenizer, train_dataset=ds['train'], eval_dataset=ds['validation'], dataset_text_field='text', max_seq_length=4096, args=TrainingArguments(output_dir='./out', per_device_train_batch_size=2, gradient_accumulation_steps=4, num_train_epochs=2, learning_rate=2e-4, fp16=True, logging_steps=10))\n",
                        "trainer.train()\n",
                        "model.save_pretrained_gguf('./gguf_out', tokenizer, quantization_method='q4_k_m')\n",
                        "print('训练完成！请在左侧文件栏下载 gguf_out/*.gguf，并用 ollama create 导入本机！')\n",
                    ],
                },
            ],
        }
        (bundle_dir / "LearnEasy_Colab_LoRA_Train.ipynb").write_text(
            json.dumps(colab_nb, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        (bundle_dir / "README_OFFLINE_TRAIN.md").write_text(
            f"""# LearnEasy 专属离线小模型训练与导入指南

本微调包由 LearnEasy 自动从您的本地教材原文、知识点梳理、难点提高、试卷与已核验插图中蒸馏生成。

## 一、免训练立即离线（最快 3 分钟）
1. 在电脑 / Mac 安装 [Ollama](https://ollama.com)。
2. 终端拉取开源中小学友好小模型：
   ```bash
   ollama pull qwen2.5:7b
   ollama pull qwen2.5vl:7b
   ```
3. 可选安装轻量离线扫描 OCR（约 20MB，纯 CPU 秒级解析扫描 PDF）：
   ```bash
   pip install rapidocr-onnxruntime
   ```
4. 在 LearnEasy「系统设置 → AI 引擎 → 离线小模型」一键开启 **100% 离线模式**。

## 二、用本教材数据集微调专属小模型（推荐）
- **Apple Silicon Mac (M1/M2/M3/M4 16GB+)**：直接运行 `bash train_mlx_mac.sh`。
- **Windows / Linux NVIDIA 独显 (8GB+)**：运行 `python train_unsloth_cuda.py`。
- **无独立显卡**：将 `LearnEasy_Colab_LoRA_Train.ipynb` 与 `data/` 上传至 Google Colab 免费 T4 GPU 运行。

## 三、导入本机 Ollama 彻底断网运行（电脑 & 安卓 Termux 通用）
将导出的 `.gguf` 命名为 `{model_name}-q4_k_m.gguf` 放到本目录，执行：
```bash
ollama create {model_name} -f Modelfile
```
随后在 LearnEasy「系统设置 → AI 引擎」中选择 `ollama_local`（`{model_name}`）即可自动按需拉起本机 Ollama 彻底断网使用；切回云端模型时将自动关闭 Ollama 释放内存！

- **安卓手机/平板单机离线（方案 B）**：将 `.gguf` 拷入手机 `Download` 目录，在 Termux 中运行：
  `learneasy-import-gguf /sdcard/Download/{model_name}-q4_k_m.gguf {model_name}`
""",
            encoding="utf-8",
        )
