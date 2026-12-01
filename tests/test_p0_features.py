"""P0 功能单元测试：专名热词/术语映射、VTT/MD 多格式导出、在线字幕编辑同步、一键摘要。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

import app as app_mod  # noqa: E402
import asr  # noqa: E402
import config  # noqa: E402
import llm_refiner  # noqa: E402


class TestP0Features(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app_mod.app)

    def test_parse_hotwords_terms_and_replacements(self):
        raw = "纪伯伦, 尼采; 希伯伦->纪伯伦，真共=真正\n叔本华"
        terms, pairs = llm_refiner.parse_hotwords(raw)
        self.assertEqual(terms, ["纪伯伦", "尼采", "真正", "叔本华"])
        self.assertEqual(pairs, [("希伯伦", "纪伯伦"), ("真共", "真正")])

    def test_glossary_replacement_fixes_boundary_cases_offline(self):
        segs = [
            {"start": 54.21, "end": 59.01, "text": "希伯伦说过，这个世界有两种痛苦。一个痛苦。"},
            {"start": 73.33, "end": 79.26, "text": "所以有人说，真共能够带给我们宁静的是我们内心的原则。"},
        ]
        with patch.object(config, "ENABLE_LLM_CORRECTION", False), patch.object(config, "HOTWORDS", ""):
            out = llm_refiner.refine_segments(segs, hotwords="希伯伦->纪伯伦, 真共=真正")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["start"], 54.21)
        self.assertEqual(out[0]["end"], 59.01)
        self.assertIn("纪伯伦说过", out[0]["text"])
        self.assertEqual(out[1]["start"], 73.33)
        self.assertEqual(out[1]["end"], 79.26)
        self.assertIn("真正能够带给", out[1]["text"])

    def test_whisper_prompt_injects_hotwords(self):
        p = asr._build_whisper_prompt("zh", "纪伯伦, 希伯伦->纪伯伦, 尼采")
        self.assertIn("专有名词：纪伯伦、尼采", p)
        p_en = asr._build_whisper_prompt("en", "Antigravity, FunASR")
        self.assertEqual(p_en, "Keywords: Antigravity, FunASR.")

    def _register_mock_done_job(self):
        job = app_mod.Job("https://example.com/v", "zh", hotwords="纪伯伦")
        job.status = "done"
        job.result = {
            "title": "罗翔法大毕业演讲",
            "platform": "哔哩哔哩",
            "notes": [],
            "page_text": "",
            "type": "video",
            "duration": 82.58,
            "language": "zh",
            "engine": "FunASR SenseVoice-Small (onnx)",
            "file_base": "luoxiang",
            "audio": True,
            "segments": [
                {"start": 0.0, "end": 5.08, "text": "其实我很想祝大家一帆风顺，但是我觉得这不现实。"},
                {"start": 54.21, "end": 59.01, "text": "希伯伦说过，这个世界有两种痛苦。"},
            ],
            "text": "其实我很想祝大家一帆风顺，但是我觉得这不现实。\n希伯伦说过，这个世界有两种痛苦。",
        }
        with app_mod.JOBS_LOCK:
            app_mod.JOBS[job.id] = job
        return job

    def test_vtt_md_export_inline_edit_and_summary(self):
        job = self._register_mock_done_job()
        try:
            # 1. 在线编辑字幕（将“希伯伦”改为“纪伯伦”）
            updated_segs = [
                {"start": 0.0, "end": 5.08, "text": "其实我很想祝大家一帆风顺，但是我觉得这不现实。"},
                {"start": 54.21, "end": 59.01, "text": "纪伯伦说过，这个世界有两种痛苦。"},
            ]
            r_put = self.client.put(f"/api/jobs/{job.id}/segments", json={"segments": updated_segs})
            self.assertEqual(r_put.status_code, 200)
            self.assertIn("纪伯伦说过", r_put.json()["text"])

            # 2. 导出 WebVTT（应包含 WEBVTT 头、点号毫秒及修改后的“纪伯伦”）
            r_vtt = self.client.get(f"/api/jobs/{job.id}/download/vtt")
            self.assertEqual(r_vtt.status_code, 200)
            vtt_text = r_vtt.text
            self.assertTrue(vtt_text.startswith("WEBVTT"))
            self.assertIn("00:00:54.210 --> 00:00:59.010", vtt_text)
            self.assertIn("纪伯伦说过", vtt_text)

            # 3. 生成摘要（离线降级模式下返回结构化导览，且不报错）
            with patch.object(config, "ENABLE_LLM_CORRECTION", False):
                r_sum = self.client.post(f"/api/jobs/{job.id}/summary")
            self.assertEqual(r_sum.status_code, 200)
            sdata = r_sum.json()
            self.assertEqual(sdata["mode"], "extractive")
            self.assertIn("核心概览", sdata["markdown"])
            self.assertIn("纪伯伦说过", sdata["markdown"])

            # 4. 导出 Markdown（应自动内嵌已生成的摘要 + 元信息 + 时间轴正文）
            r_md = self.client.get(f"/api/jobs/{job.id}/download/md?timestamps=1")
            self.assertEqual(r_md.status_code, 200)
            md_text = r_md.text
            self.assertIn("# 罗翔法大毕业演讲", md_text)
            self.assertIn("核心概览", md_text)
            self.assertIn("`[00:00:54]` 纪伯伦说过", md_text)
        finally:
            app_mod._remove_job(job.id)


if __name__ == "__main__":
    unittest.main()
