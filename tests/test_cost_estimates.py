"""Unit tests for public-rate OpenAI cost estimates."""

from panther_journal import cost_estimates


def test_gpt_6_1_terra_text_estimate():
    usage = {
        'input_tokens': 1_000_000,
        'input_tokens_details': {'cached_tokens': 200_000},
        'output_tokens': 100_000,
    }
    estimate = cost_estimates.openai('gpt-6.1-terra', usage)
    assert estimate is not None
    assert estimate['amount'] == '1.31'
    assert estimate['currency'] == 'USD'
    assert estimate['rateAsOf'] == '2026-12-06'
    assert estimate['evidence']['url'] == 'https://developers.openai.com/api/docs/models/gpt-6.1-terra'
    assert estimate['evidence']['inputs']['usdPerMillionTokens'] == {
        'input': '1',
        'cachedInput': '0.05',
        'output': '5',
    }
    assert estimate['assumptions'] == []

    snapshot = cost_estimates.openai(
        'gpt-6.1-terra-2026-11-01',
        {'input_tokens': 500_000, 'output_tokens': 200_000},
    )
    assert snapshot is not None
    assert snapshot['amount'] == '1.5'
    assert snapshot['evidence']['url'] == 'https://developers.openai.com/api/docs/models/gpt-6.1-terra'


def test_gpt_image_2_usage_and_fallback_estimates():
    usage = {
        'input_tokens_details': {'text_tokens': 100_000, 'image_tokens': 250_000},
        'output_tokens': 50_000,
    }
    estimate = cost_estimates.openai('gpt-image-2', usage)
    assert estimate is not None
    assert estimate['amount'] == '4'
    assert estimate['rateAsOf'] == '2026-12-06'
    assert estimate['evidence']['url'] == 'https://developers.openai.com/api/docs/models/gpt-image-2'
    assert estimate['evidence']['inputs']['usdPerMillionTokens'] == {
        'textInput': '5',
        'imageInput': '8',
        'imageOutput': '30',
    }

    fallback = cost_estimates.openai(
        'gpt-image-2',
        request={'size': '1024x1024', 'quality': 'medium', 'n': 1},
    )
    assert fallback is not None
    assert fallback['amount'] == '0.053'
    assert fallback['scope'] == 'image-output'
    assert fallback['rateAsOf'] == '2026-12-06'

    snapshot_fallback = cost_estimates.openai(
        'gpt-image-2-2026-11-01',
        request={'size': '1024x1024', 'quality': 'medium'},
    )
    assert snapshot_fallback is not None
    assert snapshot_fallback['amount'] == '0.053'


def test_retired_and_existing_models_still_estimate():
    image_1_usage = cost_estimates.openai(
        'gpt-image-1',
        {
            'input_tokens_details': {'text_tokens': 100_000, 'image_tokens': 100_000},
            'output_tokens': 100_000,
        },
    )
    assert image_1_usage is not None
    assert image_1_usage['amount'] == '5.5'
    assert image_1_usage['evidence']['url'] == 'https://developers.openai.com/api/docs/models/gpt-image-1'

    image_1_fallback = cost_estimates.openai(
        'gpt-image-1',
        request={'size': '1024x1024', 'quality': 'medium', 'n': 1},
    )
    assert image_1_fallback is not None
    assert image_1_fallback['amount'] == '0.042'

    for model, expected in (
        ('gpt-image-1.5', '0.034'),
        ('gpt-image-1-mini', '0.011'),
    ):
        estimate = cost_estimates.openai(
            model,
            request={'size': '1024x1024', 'quality': 'medium', 'n': 1},
        )
        assert estimate is not None
        assert estimate['amount'] == expected

    mini = cost_estimates.openai(
        'gpt-5-mini',
        {
            'input_tokens': 1_000_000,
            'input_tokens_details': {'cached_tokens': 0},
            'output_tokens': 1_000_000,
        },
    )
    assert mini is not None
    assert mini['amount'] == '2.25'


def test_gpt_image_2_6_flare_usage_and_fallback_estimates():
    usage = {
        'input_tokens_details': {'text_tokens': 100_000, 'image_tokens': 250_000},
        'output_tokens': 50_000,
    }
    estimate = cost_estimates.openai('gpt-image-2.6-flare', usage)
    assert estimate is not None
    assert estimate['amount'] == '4'
    assert estimate['rateAsOf'] == '2026-12-06'
    assert estimate['evidence']['url'] == 'https://developers.openai.com/api/docs/models/gpt-image-2.6-flare'
    assert estimate['evidence']['inputs']['usdPerMillionTokens'] == {
        'textInput': '5',
        'imageInput': '8',
        'imageOutput': '30',
    }

    fallback = cost_estimates.openai(
        'gpt-image-2.6-flare',
        request={'size': '1024x1024', 'quality': 'medium', 'n': 1},
    )
    assert fallback is not None
    assert fallback['amount'] == '0.044'
    assert fallback['scope'] == 'image-output'
    assert fallback['rateAsOf'] == '2026-12-06'


def test_openrouter_wan_3_0_estimate():
    est = cost_estimates.openrouter('wan-3.0', {'duration': 8, 'resolution': '480p'})
    assert est is not None
    assert est['amount'] == '0.4'
    assert est['currency'] == 'USD'
    assert est['rateAsOf'] == '2026-12-15'
    assert est['evidence']['inputs']['model'] == 'alibaba/wan-3.0'
    assert est['evidence']['inputs']['usdPerSecond'] == '0.05'
