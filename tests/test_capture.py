import time
from unittest.mock import MagicMock, patch

import numpy as np

from vex_notebook_stt.audio.capture import Recorder


def test_stop_finalizes_a_valid_wav_file(tmp_path):
    out = tmp_path / "session.wav"
    with patch("vex_notebook_stt.audio.capture.sd.InputStream") as mock_stream_cls:
        stream = MagicMock()
        mock_stream_cls.return_value = stream
        recorder = Recorder(out)
        recorder.start()

        callback = mock_stream_cls.call_args.kwargs["callback"]
        for _ in range(5):
            callback(np.zeros((1600, 1), dtype=np.float32), 1600, None, None)

        duration = recorder.stop()

    assert duration > 0
    assert not recorder.driver_unresponsive
    # A previous bug left the WAV header unfinalized whenever the driver hung,
    # producing a file the stdlib `wave` module (and anything stricter than
    # libsndfile's tolerant reader) couldn't open at all.
    import wave

    with wave.open(str(out)) as w:
        assert w.getnframes() == 1600 * 5


def test_stop_returns_promptly_even_if_the_driver_hangs(tmp_path):
    """Regression: a real-world hang inside PortAudio's stream.close() froze the
    whole process forever, with no way to Ctrl-C out, and corrupted the WAV file
    because the writer thread never got to finalize its header. stop() must
    always return within its bounded timeout regardless of what the OS does."""
    out = tmp_path / "session.wav"
    with patch("vex_notebook_stt.audio.capture.sd.InputStream") as mock_stream_cls:
        stream = MagicMock()
        stream.close.side_effect = lambda: time.sleep(30)  # simulates a hung HAL call
        mock_stream_cls.return_value = stream
        recorder = Recorder(out)
        recorder.start()

        callback = mock_stream_cls.call_args.kwargs["callback"]
        callback(np.zeros((1600, 1), dtype=np.float32), 1600, None, None)

        started = time.monotonic()
        duration = recorder.stop()
        elapsed = time.monotonic() - started

    assert elapsed < 6, "stop() must not block on a hung audio driver"
    assert recorder.driver_unresponsive is True
    assert duration > 0

    # Even though the driver never confirmed closing, the file must still be valid —
    # this is what makes the recording safe to import instead of silently corrupted.
    import wave

    with wave.open(str(out)) as w:
        assert w.getnframes() == 1600
