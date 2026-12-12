"""Regression tests for model- and hardware-aware planning without a GPU."""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_manager as manager
from adaptive_policy import GIB, ModelProfile, fit_context, kv_bytes


def gguf_string(value):
    data = value.encode()
    return struct.pack("<Q", len(data)) + data


class AdaptiveStrategyTests(unittest.TestCase):
    def test_model_metadata_and_renamed_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manager, "CACHE_FILE", os.path.join(tmp, "cache.json")):
            fields = {"context_length": 2048, "block_count": 32, "attention.head_count": 32,
                      "attention.head_count_kv": 4, "embedding_length": 4096}
            header = b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields) + 1)
            header += gguf_string("general.architecture") + struct.pack("<I", 8) + gguf_string("llama")
            for key, value in fields.items():
                header += gguf_string("llama." + key) + struct.pack("<II", 4, value)
            plans = []
            for name in ("Flash-Next-UD-IQ1_S.gguf", "renamed.gguf"):
                path = Path(tmp, name)
                path.write_bytes(header)
                profile = manager.read_gguf_full_profile(str(path))
                self.assertEqual(profile.metadata, manager.read_gguf_full_profile(str(path)).metadata)
                self.assertEqual(kv_bytes(profile), 32 * 4 * 256 * 34 / 32)
                plans.append(self.plan(str(path), 4, 11, 4))
                self.assertEqual(int(plans[-1][1]), 4 * 2048)
            self.assertEqual(plans[0], plans[1])

    def plan(self, path, size, free, slots):
        with patch.object(manager, "get_system_ram_info", return_value=(32, 12, 20)), \
             patch.object(manager, "get_system_vram_info", return_value=("GPU", max(12, free + 1), 1, free)), \
             patch.object(manager, "get_gguf_total_size_info", return_value=(size * GIB, 1, 1, False, True)), \
             patch.object(manager, "_bat_write") as emit:
            manager.calc_strategy(path, "1", "1", "0", "3", slots)
        parts = emit.call_args.args[0].strip().split(":")
        self.assertEqual(len(parts), 8)
        return parts

    def test_hot_cache_opt_in_and_budget(self):
        profile = ModelProfile((40, "moe", 128, 3, 15, 40, False), {"context_length": 32768})
        env = {"QIDONG_HOT_EXPERTS": "", "QIDONG_EXPERT_MIB": "", "QIDONG_GPU_HANDOFF": "1"}
        with patch.object(manager, "read_gguf_full_profile", return_value=profile), patch.dict(os.environ, env):
            fixed = self.plan("sample.gguf", 18, 10, 1)
            self.assertIn("-ncmoe", fixed[3])
            os.environ["QIDONG_HOT_EXPERTS"] = "1"
            hot = self.plan("sample.gguf", 18, 10, 1)
            self.assertIn("--moe-cache-mib", hot[3])
            os.environ["QIDONG_EXPERT_MIB"] = "1024"
            self.assertIn("--moe-cache-mib 1024 ", self.plan("sample.gguf", 18, 10, 1)[3])
            os.environ["QIDONG_EXPERT_MIB"] = "65536"
            self.assertEqual(hot, self.plan("sample.gguf", 18, 10, 1))
            self.assertNotIn("--moe-cache-mib", self.plan("sample.gguf", 18, 32, 1)[3])
            os.environ["QIDONG_GPU_HANDOFF"] = "0"
            self.assertEqual(fixed, self.plan("sample.gguf", 18, 10, 1))

    def test_moe_rename_pressure_and_gpu_upgrade(self):
        profile = ModelProfile((48, "qwen4exp", 512, 4, 40, 48, False), {"context_length": 8192})
        with patch.object(manager, "read_gguf_full_profile", return_value=profile):
            high = self.plan("Swift-Flash-Next.gguf", 48, 11, 1)
            self.assertEqual(high, self.plan("renamed.gguf", 48, 11, 1))
            self.assertIn("-cmoe", high[3])
            low = self.plan("renamed.gguf", 48, 0.7, 1)
            self.assertEqual(low[0], "0")
            self.assertIn("-nkvo", low[3])
            upgraded = self.plan("renamed.gguf", 48, 64, 4)
            self.assertEqual(upgraded[0], "99")
            self.assertNotIn("-cmoe", upgraded[3])
            self.assertEqual(int(upgraded[1]), 32768)

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_only_startup_oom_retries(self):
        import ai_cpu_policy
        from adaptive_policy import spawn_engine
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp, "engine.py")
            args = [sys.executable, str(program), "--log-file", "unused", "-np", "4",
                    "-c", "32768", "-ngl", "99", "--moe-cache-mib", "4096"]
            for diagnostic, expected in [("failed to allocate buffer", 2),
                                         ("unknown pre-tokenizer", 1),
                                         ("model loaded; out of memory", 1)]:
                program.write_text("import sys\nprint(" + repr(diagnostic) + ", file=sys.stderr)\nsys.exit(1)\n")
                with patch.object(ai_cpu_policy, "_run_once", side_effect=lambda cmd, report: spawn_engine(cmd, report).wait()) as launch:
                    self.assertEqual(ai_cpu_policy.run(args), 1)
                    self.assertEqual(launch.call_count, expected)
                    if expected == 2:
                        retry = launch.call_args.args[0]
                        self.assertEqual(retry[retry.index("-np") + 1], "4")
                        self.assertEqual(retry[retry.index("-c") + 1], "16384")
                        self.assertEqual(retry[retry.index("--moe-cache-mib") + 1], "2048")

    def test_budget_smaller_than_one_slot(self):
        profile = ModelProfile((40, "llama", 0, 0, 0, 0, False), {})
        with self.assertRaises(ValueError):
            fit_context(profile, 8192, 4, 0, False)


if __name__ == "__main__":
    unittest.main()
