#!/usr/bin/env python3
"""Static contracts for the canonical local build and deploy entry points."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


HB_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = HB_ROOT / "integration" / "scripts"


class BuildDeployPathTests(unittest.TestCase):
    def test_build_script_builds_canonical_tree_with_configurable_parallelism(self):
        hb = (HB_ROOT / "hb").read_text()
        build = hb.split("build_dev_controller() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('cmake -S "$HIGH_DIR" -B "$HIGH_DIR/build" -DCMAKE_BUILD_TYPE=Release', build)
        self.assertIn('--parallel "${HB_BUILD_JOBS:-$(nproc)}"', build)
        self.assertNotIn("--target run_r1", build)

    def test_hb_routes_through_the_guarded_scripts(self):
        hb = (HB_ROOT / "hb").read_text()
        # Service control always goes through stack_ctl.sh (DISARMED guard),
        # locally on the robot or over SSH.
        self.assertIn('exec bash "$OPS/stack_ctl.sh" "$1"', hb)
        self.assertIn('"bash /home/unitree/HB/integration/scripts/stack_ctl.sh $1"', hb)
        self.assertNotIn("deploy_policy.sh", hb)
        self.assertNotIn("systemctl", hb)

    def test_removed_deploy_commands_name_the_new_ones(self):
        for command in ("deploy", "diff", "rollback", "pull", "field"):
            done = subprocess.run(["bash", str(HB_ROOT / "hb"), command], env=dict(os.environ, HB_MODE="dev"), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("./hb_new_full.sh", done.stdout)

    def test_service_control_runs_the_guarded_script_over_ssh(self):
        with tempfile.TemporaryDirectory() as folder:
            ssh = Path(folder) / "ssh"
            ssh.write_text('#!/bin/bash\necho "$*" >>"$LOG"\n[ "${@: -1}" = true ] || exit 7\n')
            ssh.chmod(0o755)
            env = dict(os.environ, HB_MODE="dev", ROBOT="unitree@robot", LOG=folder + "/log", PATH=folder + ":" + os.environ["PATH"])
            env.pop("HB_SSH_CONTROL_PATH", None)
            done = subprocess.run(["bash", str(HB_ROOT / "hb"), "restart", "high"], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
            self.assertEqual(done.returncode, 7, done.stdout)        # the robot's answer is passed on
            self.assertTrue((Path(folder) / "log").read_text().endswith(
                "unitree@robot bash /home/unitree/HB/integration/scripts/stack_ctl.sh restart-high\n"))

    def test_nothing_names_a_removed_script(self):
        names = ("deploy_" + "stack", "copy_" + "hb_new", "robot_" + "steps")
        for folder in ("integration", "teleop", "voice", "assistant", "docs", "object_search", "controller/src", "controller/config"):
            for path in (HB_ROOT / folder).rglob("*"):
                if path.suffix not in (".py", ".sh", ".md", ".cpp", ".yaml", ".in") or "ai_improvement" in path.parts or "third_party" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if path.name == "ApplicationInit.cpp":      # one old comment: changing it would make the robot build the controller again
                    text = text.replace("// Hợp đồng máy-đọc cho chuỗi deploy. preflight.sh, " + names[0] + ".sh và", "")
                for name in names:
                    self.assertNotIn(name, text, path)

    def test_manifest_uses_the_canonical_build(self):
        self.assertNotIn("hb-model-check", (SCRIPTS / "update_model_manifest.sh").read_text())


if __name__ == "__main__":
    unittest.main()
