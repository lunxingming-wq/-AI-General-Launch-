"""Regression tests for the optional handoff. No downloads, GPU, or live apps required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gpu_handoff as handoff


class HandoffTest(unittest.TestCase):
    def test_no_optional_installation(self):
        cmd = ["llama-server.exe", "-m", "demo.gguf"]
        with patch.dict(os.environ, {"QIDONG_GPU_LEASE": "old"}, clear=True):
            plain, env = handoff.prepare(cmd)
            self.assertEqual(plain, cmd)
            self.assertNotIn("QIDONG_GPU_LEASE", env)
            self.assertNotIn("QIDONG_IDLE_EVENT", env)

    def test_hot_cache_requirements(self):
        for flags in (["-ncmoe", "5"], ["--moe-cache-mib", "0"], ["--moe-cache-mib"],
                      ["--moe-cache-mib=512", "-md", "draft.gguf"],
                      ["--moe-cache-mib", "512", "--model-draft=draft.gguf"]):
            self.assertFalse(handoff._profile_enabled(flags))
        self.assertTrue(handoff._profile_enabled(["--moe-cache-mib=512"]))

    def test_revision_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            engine = root / "optional"
            engine.mkdir()
            orig = root / "llama-server.exe"
            orig.touch()
            upstream = root / "llama.dll"
            upstream.write_bytes(b"original")
            for name in ("llama-server-idle.exe", "llama-server-idle-impl.dll", "llama.dll"):
                (engine / name).touch()
            model = root / "demo.gguf"
            model.touch()
            cmd = [str(orig), "-m", str(model), "--moe-cache-mib", "1024", "--port", "8081"]
            with patch.object(handoff, "ENGINE", engine), patch.object(handoff, "MANIFEST", engine / "engine.json"), \
                    patch.dict(os.environ, {"LOCALAPPDATA": str(root), "QIDONG_GPU_HANDOFF": "1"}), \
                    patch.object(sys, "argv", ["gpu_handoff.py", "--register", "1579b0254", "--original", str(orig)]):
                self.assertEqual(handoff.main(), 0)
                # A stored directory alias can resolve to the same installed engine.
                record = json.loads(handoff.MANIFEST.read_text("utf-8"))
                record["original"] = str(engine / ".." / orig.name)
                handoff.MANIFEST.write_text(json.dumps(record), encoding="utf-8")
                plain = cmd[:3] + ["-ncmoe", "8"]
                self.assertNotIn("QIDONG_EXPERT_PROFILE", handoff.prepare(plain)[1])
                args, env = handoff.prepare(cmd)
                self.assertEqual(args[0], str(engine / "llama-server-idle.exe"))
                self.assertEqual(args[-2:], ["--sleep-idle-seconds", "900"])
                self.assertIn("QIDONG_EXPERT_PROFILE", env)
                before = env["QIDONG_EXPERT_PROFILE"]
                self.assertEqual(before, handoff.prepare(args)[1]["QIDONG_EXPERT_PROFILE"])
                model.write_bytes(b"updated")
                self.assertNotEqual(before, handoff.prepare(args)[1]["QIDONG_EXPERT_PROFILE"])
                self.assertEqual(handoff.prepare(args)[0], args)
                explicit = cmd + ["--sleep-idle-seconds", "90"]
                self.assertEqual(handoff.prepare(explicit)[0][-2:], explicit[-2:])
                model.write_bytes(b"new")
                self.assertNotEqual(handoff.prepare(cmd)[1]["QIDONG_EXPERT_PROFILE"], env["QIDONG_EXPERT_PROFILE"])
                upstream.write_bytes(b"upgrade")
                with self.assertRaises(ValueError):
                    handoff.prepare(cmd)

    @unittest.skipUnless(sys.platform == "win32", "Windows worker")
    def test_reuse_local_drawing(self):
        import comfy_launcher
        with patch.object(comfy_launcher, "ready", return_value=True), \
                patch.object(comfy_launcher, "start_server") as start, \
                patch.object(comfy_launcher, "get_local", return_value=b'<meta name="application-name" content="qidong-workspace">'), \
                patch.object(os, "startfile") as opened:
            comfy_launcher.launch()
            start.assert_not_called()
            opened.assert_called_once_with("http://127.0.0.1:8080/workspace.html#draw")


if __name__ == "__main__":
    unittest.main()
