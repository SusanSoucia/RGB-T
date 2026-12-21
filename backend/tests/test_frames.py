from app.services.frames import effective_stride, expected_samples


def test_unlimited_uses_configured_stride():
    assert effective_stride(277, 1, 0) == 1
    assert effective_stride(277, 1, None) == 1
    assert effective_stride(277, 5, 0) == 5


def test_unlimited_expected_samples():
    assert expected_samples(277, 1, 0) == 277
    assert expected_samples(277, 1, None) == 277
    assert expected_samples(277, 5, 0) == 56


def test_limited_still_spreads_across_video():
    assert effective_stride(277, 1, 100) == 3
    assert expected_samples(277, 1, 100) == 93
    assert effective_stride(277, 5, 100) == 5
    assert expected_samples(277, 5, 100) == 56
