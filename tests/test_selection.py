from selection import comparison_rows, split_general


def test_general_mining_does_not_require_competition_data():
    assert comparison_rows(None) == []


def test_general_export_preserves_variants_and_holds_out_entire_family():
    rows = [
        dict(instance_id="a", repo="hold/out", family="related"),
        dict(instance_id="b", repo="other/repo", family="related"),
        dict(instance_id="c", repo="other/repo", family="different"),
    ]
    result = split_general(rows, ["HOLD/OUT"])
    assert result["validation"] == ["a", "b"]
    assert result["training"] == ["c"]
    assert result["actual_size"] == 3
    assert split_general(list(reversed(rows)), ["hold/out"]) == result


def test_general_does_not_enforce_repository_sampling_caps():
    rows = [dict(instance_id=str(i), repo="one/repo", family=str(i)) for i in range(30)]
    assert len(split_general(rows)["training"]) == 30
