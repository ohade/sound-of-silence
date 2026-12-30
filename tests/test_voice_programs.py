import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

PROGRAM = Path(__file__).resolve().parent.parent / "bin/voice-programs"

FAKE_LAUNCHCTL = """#!/bin/bash
echo "$*" >> "$CALLS"
label="${2##*/}"
case "$1" in
  print) [[ -e "$LOADED/$label" ]] ;;
  bootout) rm "$LOADED/$label" ;;
esac
"""
FAKE_VOICEMODE = """#!/bin/bash
echo "voicemode $*" >> "$CALLS"
[[ "$1 $2" == "service start" ]] && touch "$LOADED/com.voicemode.$3"
"""
FAKE_STT_TOGGLE = """#!/bin/bash
echo "stt-toggle $*" >> "$CALLS"
[[ "$1" == mlx ]] && touch "$LOADED/com.voicemode.mlx-whisper"
"""
FAKE_CURL = """#!/bin/bash
case "$*" in *2022*) name=whisper ;; *2023*) name=mlx-whisper ;; *8880*) name=kokoro ;; esac
[[ -e "$LOADED/com.voicemode.$name" && ! -e "$SILENT" ]]
"""
LONG_AGO = time.time() - 16 * 60
A_MOMENT_AGO = time.time() - 14 * 60


class VoiceProgramsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.loaded = self.home / "loaded"
        self.calls = self.home / "calls"
        self.agents = self.home / "Library/LaunchAgents"
        self.logs = self.home / ".voicemode/logs/kokoro"
        for made in (self.loaded, self.agents, self.logs, self.home / "programs"):
            made.mkdir(parents=True)
        self.calls.touch()
        for place, text in (
            ("programs/launchctl", FAKE_LAUNCHCTL),
            ("programs/curl", FAKE_CURL),
            (".local/bin/voicemode", FAKE_VOICEMODE),
            (".voicemode/services/mlx-whisper/stt-toggle.sh", FAKE_STT_TOGGLE),
        ):
            program = self.home / place
            program.parent.mkdir(parents=True, exist_ok=True)
            program.write_text(text)
            program.chmod(0o755)
        for name in ("whisper", "mlx-whisper", "kokoro"):
            (self.agents / f"com.voicemode.{name}.plist").touch()

    def run_program(self, *arguments, wait_seconds="1"):
        environment = os.environ | {
            "HOME": str(self.home),
            "PATH": f"{self.home / 'programs'}:/usr/bin:/bin",
            "LOADED": str(self.loaded),
            "CALLS": str(self.calls),
            "SILENT": str(self.home / "silent"),
            "VOICE_WAIT_SECONDS": wait_seconds,
        }
        return subprocess.run([PROGRAM, *arguments], env=environment, capture_output=True, text=True, timeout=30)

    def running(self):
        return {path.name.removeprefix("com.voicemode.") for path in self.loaded.iterdir()}

    def last_used(self, when):
        for path in self.home.glob(".voicemode/**/*"):
            if path.is_file():
                os.utime(path, (when, when))

    def test_start_runs_only_the_small_program(self):
        self.assertEqual(self.run_program("start").returncode, 0)
        self.assertEqual(self.running(), {"whisper"})

    def test_start_runs_the_programs_it_is_given(self):
        self.assertEqual(self.run_program("start", "kokoro", "mlx-whisper").returncode, 0)
        self.assertEqual(self.running(), {"kokoro", "mlx-whisper"})

    def test_a_running_program_is_not_started_again(self):
        self.run_program("start")
        self.calls.write_text("")

        self.assertEqual(self.run_program("start").returncode, 0)
        self.assertNotIn("service start", self.calls.read_text())

    def test_wait_starts_the_program_and_ends_when_it_answers(self):
        self.assertEqual(self.run_program("wait").returncode, 0)
        self.assertEqual(self.running(), {"whisper"})

    def test_wait_gives_up_on_a_program_that_never_answers(self):
        (self.home / "silent").touch()

        waited = self.run_program("wait")

        self.assertEqual(waited.returncode, 1)
        self.assertIn("whisper did not start within 1 seconds", waited.stderr)

    def test_wait_ends_at_once_when_the_program_is_not_installed(self):
        (self.agents / "com.voicemode.whisper.plist").unlink()

        waited = self.run_program("wait", wait_seconds="60")

        self.assertEqual(waited.returncode, 1)
        self.assertIn("whisper is not installed", waited.stderr)

    def test_an_unknown_name_is_refused(self):
        refused = self.run_program("start", "wisper")

        self.assertEqual(refused.returncode, 1)
        self.assertIn("Unknown voice program: wisper", refused.stderr)

    def test_stop_ends_every_program(self):
        self.run_program("start", "whisper", "mlx-whisper", "kokoro")

        self.assertEqual(self.run_program("stop").returncode, 0)
        self.assertEqual(self.running(), set())

    def test_a_stopped_program_can_start_again(self):
        self.run_program("start")
        self.run_program("stop")

        self.run_program("start")

        self.assertEqual(self.running(), {"whisper"})

    def test_programs_stop_after_fifteen_minutes_without_use(self):
        self.run_program("start", "whisper", "kokoro")
        self.last_used(LONG_AGO)

        self.assertEqual(self.run_program("stop-unused").returncode, 0)
        self.assertEqual(self.running(), set())

    def test_programs_stay_for_fifteen_minutes_after_a_use(self):
        self.run_program("start")
        self.last_used(A_MOMENT_AGO)

        self.assertEqual(self.run_program("stop-unused").returncode, 0)
        self.assertEqual(self.running(), {"whisper"})

    def test_speech_that_another_tool_makes_counts_as_a_use(self):
        self.run_program("start", "kokoro")
        self.last_used(LONG_AGO)
        (self.logs / "kokoro.out.log").write_text("Generating audio")

        self.run_program("stop-unused")

        self.assertEqual(self.running(), {"kokoro"})

    def test_waiting_again_counts_as_a_use(self):
        self.run_program("start")
        self.last_used(LONG_AGO)
        self.run_program("wait")

        self.run_program("stop-unused")

        self.assertEqual(self.running(), {"whisper"})


if __name__ == "__main__":
    unittest.main()
