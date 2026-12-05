"""Grouping repeated log lines for display."""

from nightwatch.agents.evidence_groups import group_evidence


def line(time, mb, message="high memory usage", severity="WARNING", **fields):
    return f"transactions log {time} {severity} {message} {dict(memory_mb=mb, **fields)}"


def test_repeated_lines_become_one_and_keep_every_id():
    evidence = {
        "M1": "transactions memory_mb per minute: [['06:00', 289.1]]",
        "L2": line("06:00:57", 281.8),
        "L5": line("06:00:58", 282.9),
        "L8": line("06:01:02", 296.0),
        "L9": line("06:01:03", 296.0, message="other"),
    }
    grouped = group_evidence(["M1", "L2", "L5", "L9", "L8"], evidence)
    assert [ids for ids, _ in grouped] == [["M1"], ["L2", "L5", "L8"], ["L9"]]
    assert grouped[0][1] == evidence["M1"] and grouped[2][1] == evidence["L9"]
    assert grouped[1][1] == (
        "3 × transactions WARNING high memory usage, memory_mb 281.8 → 296.0 MB, 06:00:57–06:01:02"
    )


def test_different_text_values_or_severities_stay_apart():
    evidence = {
        "L1": line("06:00:00", 1, status="a"),
        "L2": line("06:00:01", 1, status="b"),
        "L3": line("06:00:02", 1, severity="ERROR", status="a"),
    }
    assert len(group_evidence(list(evidence), evidence)) == 3


def test_numbers_that_go_up_and_down_are_not_shown_as_a_trend():
    evidence = {f"L{n}": line(f"06:00:0{n}", mb) for n, mb in enumerate([5, 9, 2], 1)}
    assert "memory_mb 2 to 9 MB" in group_evidence(list(evidence), evidence)[0][1]


def test_unknown_ids_and_unreadable_lines_are_shown_as_they_are():
    evidence = {"L1": "transactions log 06:00:00 ERROR broke {not a dict}"}
    assert group_evidence(["L1", "L7"], evidence) == [
        (["L1"], evidence["L1"]),
        (["L7"], "NEVER SHOWN TO THE AGENT"),
    ]
