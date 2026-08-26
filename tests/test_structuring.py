from vex_notebook_stt.structuring.heuristic_structurer import HeuristicStructurer
from vex_notebook_stt.structuring.openai_compat_structurer import _parse

UTTERANCES = [
    ("Alex", "The problem is the intake keeps jamming."),
    ("Sam", "We decided to drop the compression to a quarter inch."),
    ("Alex", "We tested it and it fed ten rings."),
    ("Sam", "Next step is to print new spacers."),
]


def test_heuristic_buckets_by_cue_phrase():
    draft = HeuristicStructurer().structure(UTTERANCES)

    assert draft.source == "heuristic"
    assert "jamming" in draft.problem_goal
    assert "quarter inch" in draft.design_decisions
    assert "ten rings" in draft.build_testing_steps
    assert "spacers" in draft.next_steps_actions


def test_heuristic_collects_attendees_excluding_unknown():
    draft = HeuristicStructurer().structure(UTTERANCES + [("Unknown", "mumbling")])
    assert draft.attendees == "Alex, Sam"


def test_heuristic_leaves_unsupported_sections_empty():
    draft = HeuristicStructurer().structure([("Alex", "completely unrelated chatter")])
    assert draft.problem_goal is None
    assert draft.next_steps_actions is None


def test_parse_accepts_plain_json():
    data = _parse('{"problem_goal": "intake jammed"}')
    assert data["problem_goal"] == "intake jammed"
    assert data["design_decisions"] == ""


def test_parse_strips_markdown_code_fences():
    data = _parse('```json\n{"problem_goal": "intake jammed"}\n```')
    assert data["problem_goal"] == "intake jammed"


def test_parse_joins_list_values_as_bullets():
    data = _parse('{"next_steps_actions": ["print spacers", "- retest intake"]}')
    assert data["next_steps_actions"] == "- print spacers\n- retest intake"


def test_parse_handles_null_values():
    data = _parse('{"problem_goal": null}')
    assert data["problem_goal"] == ""


def test_parse_recovers_json_embedded_in_prose():
    data = _parse('Sure! Here is the entry:\n{"problem_goal": "intake jammed"}\nHope that helps.')
    assert data["problem_goal"] == "intake jammed"
