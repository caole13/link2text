"""标点二级切分模块单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from segment_splitter import split_long_segments  # noqa: E402


class TestSegmentSplitter(unittest.TestCase):
    def _assert_invariants(self, orig_seg, sub_segs):
        """验证单条原段切分后的数学不变量：边界守恒、单调衔接、无损文本。"""
        self.assertGreaterEqual(len(sub_segs), 1)
        self.assertEqual(sub_segs[0]["start"], round(orig_seg["start"], 2))
        self.assertEqual(sub_segs[-1]["end"], round(orig_seg["end"], 2))
        for i, s in enumerate(sub_segs):
            self.assertLessEqual(s["start"], s["end"])
            self.assertTrue(s["text"].strip())
            if i > 0:
                self.assertEqual(sub_segs[i - 1]["end"], s["start"])
        # 中文场景下拼接后与原句完全一致
        joined = "".join(s["text"] for s in sub_segs)
        self.assertEqual(joined, orig_seg["text"].strip())

    def test_short_segment_passthrough(self):
        orig = [{"start": 0.0, "end": 5.08, "text": "其实我很想祝大家一帆风顺，但是我觉得这不现实。"}]
        out = split_long_segments(orig, max_seconds=8.0, max_chars=32, min_chars=6)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], orig[0])

    def test_long_speech_20s_strong_and_weak_split(self):
        orig = {
            "start": 39.00,
            "end": 59.01,
            "text": (
                "更愿意我们能够在记忆中有更多的美好，让我们平静从容的走向人生的终点。"
                "这个世界其实有很很多所谓的成功人士，他们并不值得羡慕。"
                "希伯伦说过，这个世界有两种痛苦。一个痛苦。"
            ),
        }
        out = split_long_segments([orig], max_seconds=8.0, max_chars=32, min_chars=6)
        self._assert_invariants(orig, out)
        # 20s / 82字应被合理切分为 3~5 段，且每段不应超长
        self.assertGreaterEqual(len(out), 3)
        self.assertLessEqual(len(out), 6)
        for s in out:
            self.assertLessEqual(s["end"] - s["start"], 9.5)
            # “一个痛苦。” 仅 4 字，不应被切为独立碎渣行
            self.assertNotEqual(s["text"], "一个痛苦。")

    def test_long_speech_second_20s_block(self):
        orig = {
            "start": 61.97,
            "end": 81.98,
            "text": (
                "还有一个痛苦是野心成就后的无聊。我见过很多成功的和正在追逐成功的人，"
                "他们都在这两种痛苦中双向切合。所以有人说，真共能够带给我们宁静的是我们内心的原则。"
                "当然这也需要有命运的这。"
            ),
        }
        out = split_long_segments([orig], max_seconds=8.0, max_chars=32, min_chars=6)
        self._assert_invariants(orig, out)
        self.assertGreaterEqual(len(out), 3)
        for s in out:
            self.assertLessEqual(s["end"] - s["start"], 9.5)

    def test_weak_punctuation_only_long_sentence(self):
        orig = {
            "start": 7.35,
            "end": 17.65,
            "text": "智者说，人这一生至少有三件事情是无法避免的，一个是苦难，一个是邪恶，还有一个是人生的终点。",
        }
        out = split_long_segments([orig], max_seconds=8.0, max_chars=32, min_chars=6)
        self._assert_invariants(orig, out)
        self.assertEqual(len(out), 2)
        for s in out:
            self.assertLessEqual(s["end"] - s["start"], 8.0)

    def test_no_punctuation_safe_passthrough(self):
        orig = {
            "start": 10.0,
            "end": 25.0,
            "text": "这是一段完全没有任何标点符号的超长连续语音识别结果测试文本用来验证不会乱切汉字",
        }
        out = split_long_segments([orig], max_seconds=8.0, max_chars=20, min_chars=6)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], orig)

    def test_english_long_segment_split(self):
        orig = {
            "start": 0.0,
            "end": 14.0,
            "text": (
                "The tribal chieftain called for the boy and presented him with 50.5 pieces of gold. "
                "He told him to travel across the desert and find his own personal legend."
            ),
        }
        out = split_long_segments([orig], max_seconds=8.0, max_chars=32, min_chars=6)
        self.assertEqual(len(out), 2)
        self.assertIn("50.5", out[0]["text"])
        self.assertEqual(out[0]["start"], 0.0)
        self.assertEqual(out[-1]["end"], 14.0)
        self.assertEqual(out[0]["end"], out[1]["start"])
        self.assertEqual(" ".join(s["text"] for s in out), orig["text"])

    def test_preserves_extra_metadata(self):
        orig = [
            {
                "start": 0.0,
                "end": 12.0,
                "text": "第一句足够长用来触发切分逻辑。第二句同样足够长以确保各自独立成行。",
                "speaker": "S1",
            }
        ]
        out = split_long_segments(orig, max_seconds=8.0, max_chars=20, min_chars=6)
        self.assertEqual(len(out), 2)
        for s in out:
            self.assertEqual(s["speaker"], "S1")


if __name__ == "__main__":
    unittest.main()
