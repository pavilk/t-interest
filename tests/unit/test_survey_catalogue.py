from seeds.data import INTERESTS, QUESTIONS


def test_v3_catalogue_has_exact_document_counts_and_conditions():
    assert list(map(len, INTERESTS.values())) == [
        14,
        11,
        12,
        11,
        11,
        10,
        10,
        10,
        10,
        10,
        11,
        10,
        10,
        11,
        7,
        7,
    ]
    assert len(INTERESTS) == 16
    assert sum(map(len, INTERESTS.values())) == 165
    assert len(QUESTIONS) == 36
    codes = {q[0] for q in QUESTIONS}
    assert len(codes) == 36
    assert all(code.startswith("v3_") for code in codes)
    assert QUESTIONS[0][0] == "v3_directions"
    assert [label for label, _ in QUESTIONS[0][6]] == [*INTERESTS, "Другое"]
    seen = set()
    leaves = []
    for code, _, kind, stage, required, trigger, options in QUESTIONS:
        assert stage in (1, 2, 3)
        if trigger:
            assert trigger in seen
        if kind == "multi":
            assert required
            assert options[-1] == ("Другое", None)
        for label, interest in options:
            seen.add((code, label))
            if interest:
                leaves.append(interest)
    assert leaves == [(root, child) for root, children in INTERESTS.items() for child in children]
    for code in ("v3_about", "v3_animal"):
        question = next(q for q in QUESTIONS if q[0] == code)
        assert question[2] == "text" and question[4] is False
