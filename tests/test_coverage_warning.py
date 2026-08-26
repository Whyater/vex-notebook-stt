"""A recording that captures almost no speech should say so.

An 18-minute meeting once produced 30 words because the MacBook lid was closed — the
built-in mic is disconnected in hardware then, and records digital silence. Nothing in
the app said anything; it just looked like a quiet meeting.
"""
import pytest

from vex_notebook_stt.session.orchestrator import coverage_warning


def test_flags_a_long_recording_that_captured_almost_nothing():
    warning = coverage_warning(word_count=30, duration_seconds=1106)

    assert warning is not None
    assert "18m 26s" in warning
    assert "30 words" in warning
    assert "lid" in warning.lower(), "the most common cause deserves a named fix"


def test_stays_quiet_for_a_normal_meeting():
    assert coverage_warning(word_count=2600, duration_seconds=1200) is None


def test_stays_quiet_for_a_sparse_but_plausible_session():
    """People do work quietly. 30 words/min is low but real."""
    assert coverage_warning(word_count=90, duration_seconds=180) is None


def test_does_not_judge_short_clips():
    """A 30-second clip with three words is a note to self, not a fault."""
    assert coverage_warning(word_count=3, duration_seconds=30) is None


def test_handles_a_completely_silent_recording():
    warning = coverage_warning(word_count=0, duration_seconds=600)

    assert warning is not None
    assert "0 words" in warning


@pytest.mark.parametrize("words,seconds,expected", [
    (0, 121, True),      # just over the judging threshold
    (0, 119, False),     # just under it
    (49, 120, True),     # 24.5 wpm -> below the threshold
    (50, 120, False),    # exactly 25 wpm -> at the threshold, not flagged
])
def test_thresholds(words, seconds, expected):
    assert (coverage_warning(words, seconds) is not None) is expected
