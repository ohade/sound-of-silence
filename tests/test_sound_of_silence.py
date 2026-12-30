import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

RECORDER = Path(__file__).resolve().parent.parent / "bin/sound-of-silence"

FAKE_CURL = """#!/bin/bash
echo "$*" >> "$CURL_CALLS"
case "$*" in
  *api.openai.com*) printf '{"text":"from openai"}\\n200' ;;
  *) exit 7 ;;
esac
"""
FAKE_SECURITY = "#!/bin/bash\necho fake-key\n"
FAKE_CURL_WITH_WHISPER = """#!/bin/bash
echo "$*" >> "$CURL_CALLS"
[[ -e "$WHISPER_RUNS" ]] || exit 7
case "$*" in *transcriptions*) printf '{"text":"from whisper"}\\n200' ;; esac
"""
FAKE_VOICE_PROGRAMS = """#!/bin/bash
echo "$*" >> "$VOICE_CALLS"
[[ "$1" != wait ]] || touch "$WHISPER_RUNS"
"""
FAKE_REC = "#!/bin/bash\nexec sleep 30\n"


class RecorderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.curl_calls = self.folder / "curl-calls"
        self.curl_calls.touch()
        self.add_program("curl", FAKE_CURL)
        self.add_program("security", FAKE_SECURITY)

    def add_program(self, name, text):
        program = self.folder / "programs" / name
        program.parent.mkdir(exist_ok=True)
        program.write_text(text)
        program.chmod(0o755)

    def stop_after_a_recording(self, **settings):
        recording = subprocess.Popen(["sleep", "30"])
        self.addCleanup(recording.kill)
        (self.folder / "pid").write_text(str(recording.pid))
        (self.folder / "voice.wav").write_bytes(b"sound")
        return self.run_recorder("stop", **settings)

    def run_recorder(self, command, **settings):
        environment = {name: value for name, value in os.environ.items() if name != "STT_BASE_URL"} | {
            "HOME": str(self.folder),
            "WHISPER_RUNS": str(self.folder / "whisper-runs"),
            "VOICE_CALLS": str(self.folder / "voice-calls"),
            "PATH": f"{self.folder / 'programs'}:{os.environ['PATH']}",
            "CURL_CALLS": str(self.curl_calls),
            "SOS_PID_FILE": str(self.folder / "pid"),
            "SOS_WAV_FILE": str(self.folder / "voice.wav"),
        }
        return subprocess.run(
            [RECORDER, command], env=environment | settings, capture_output=True, text=True, timeout=60
        )

    def test_a_recording_stays_on_the_mac_when_the_local_program_is_off(self):
        stopped = self.stop_after_a_recording()

        self.assertNotIn("api.openai.com", self.curl_calls.read_text())
        self.assertEqual(stopped.returncode, 1)

    def test_openai_gets_the_recording_only_when_it_is_asked_for(self):
        stopped = self.stop_after_a_recording(SOS_ALLOW_OPENAI="1")

        self.assertIn("api.openai.com", self.curl_calls.read_text())
        self.assertEqual(stopped.stdout, "from openai")

    def test_stopping_starts_the_local_program_when_it_is_off(self):
        self.add_program("curl", FAKE_CURL_WITH_WHISPER)
        self.add_program("voice-programs", FAKE_VOICE_PROGRAMS)

        stopped = self.stop_after_a_recording(SOS_VOICE_PROGRAMS=str(self.folder / "programs/voice-programs"))

        self.assertEqual(stopped.stdout, "from whisper")

    def test_the_local_program_starts_together_with_the_recording(self):
        self.add_program("voice-programs", FAKE_VOICE_PROGRAMS)
        self.add_program("rec", FAKE_REC)

        self.run_recorder(
            "start",
            SOS_VOICE_PROGRAMS=str(self.folder / "programs/voice-programs"),
            SOS_REC_BIN=str(self.folder / "programs/rec"),
        )
        self.addCleanup(self.run_recorder, "cancel")

        deadline = time.monotonic() + 10
        while not (self.folder / "voice-calls").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue((self.folder / "voice-calls").exists())
        self.assertEqual((self.folder / "voice-calls").read_text(), "start whisper\n")

    def test_another_address_never_starts_the_local_program(self):
        self.add_program("curl", "#!/bin/bash\nprintf '{\"text\":\"from elsewhere\"}\\n200'\n")
        self.add_program("voice-programs", FAKE_VOICE_PROGRAMS)

        stopped = self.stop_after_a_recording(
            STT_BASE_URL="http://127.0.0.1:9999/v1",
            SOS_VOICE_PROGRAMS=str(self.folder / "programs/voice-programs"),
        )

        self.assertEqual(stopped.stdout, "from elsewhere")
        self.assertFalse((self.folder / "voice-calls").exists())


if __name__ == "__main__":
    unittest.main()
