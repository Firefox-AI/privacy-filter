import importlib.metadata
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from ray import serve
from torch import OutOfMemoryError

from privacy_filter.core.classes import FilterRequest, Span
from privacy_filter.core.config import env
from privacy_filter.core.masking import mask_text
from privacy_filter.core.service import PrivacyFilterService, app


def test_mask_text_replaces_spans_from_right_to_left() -> None:
    text = "Email jane@example.com or call 555-0100."
    spans = [
        Span(
            category="email",
            text="jane@example.com",
            start=6,
            end=22,
            score=0.99,
        ),
        Span(
            category="phone_number",
            text="555-0100",
            start=31,
            end=39,
            score=0.98,
        ),
    ]

    assert mask_text(text, spans) == "Email [EMAIL] or call [PHONE]."


def test_mask_text_uses_category_fallback() -> None:
    text = "Token abc123"
    spans = [
        Span(
            category="unknown",
            text="abc123",
            start=6,
            end=12,
            score=0.9,
        ),
    ]

    assert mask_text(text, spans) == "Token [UNKNOWN]"


def test_mask_text_combines_adjacent_duplicate_placeholders() -> None:
    text = "Jim Bob is a man"
    spans = [
        Span(
            category="private_person",
            text="Jim",
            start=0,
            end=3,
            score=0.9999982714653015,
        ),
        Span(
            category="private_person",
            text="Bob",
            start=3,
            end=7,
            score=0.9999939203262329,
        ),
    ]

    assert mask_text(text, spans) == "[PRIVATE_PERSON] is a man"


def test_documented_ray_serve_import_path_exports_deployment() -> None:
    from privacy_filter.core.service import deployment
    from privacy_filter.service import deployment as documented_deployment

    assert documented_deployment is deployment


def test_privacy_filter_version_falls_back_without_package_metadata(monkeypatch):
    from privacy_filter.core import service

    def missing(_distribution_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(service.importlib.metadata, "version", missing)

    assert service._get_privacy_filter_version() == "0.0.0"


@pytest.fixture
def filter_service():
    service_class = PrivacyFilterService.func_or_class.__bases__[0]
    service = object.__new__(service_class)
    service.classifier = Mock(return_value=[])
    service.classifier.tokenizer.model_max_length = 3
    service.classifier.tokenizer.encode.return_value = [1, 2, 3]
    return service


def test_filter_rejects_oversized_item_before_inference(filter_service):
    classifier = filter_service.classifier
    classifier.tokenizer.encode.return_value = [1, 2, 3, 4]

    with pytest.raises(HTTPException) as exc:
        filter_service.privacy_filter(FilterRequest(items=["oversized text"]))

    assert exc.value.status_code == 413
    classifier.tokenizer.encode.assert_called_once_with(
        "oversized text", truncation=True, max_length=4
    )
    classifier.assert_not_called()


@pytest.mark.parametrize("mask", [True, False])
def test_filter_reports_each_items_input_tokens(filter_service, mask):
    filter_service.classifier.tokenizer.encode.side_effect = [[1], [1, 2, 3]]
    request = FilterRequest(items=["short", "a longer item"], mask=mask)

    response = filter_service.privacy_filter(request)

    assert [result.tokens for result in response.results] == [1, 3]
    assert [result.masked_text for result in response.results] == (
        request.items if mask else [None, None]
    )


@pytest.mark.parametrize(
    "oom",
    [
        MemoryError(),
        OutOfMemoryError(),
        RuntimeError("DefaultCPUAllocator: can't allocate memory"),
    ],
)
def test_filter_returns_503_on_oom_and_can_accept_another_request(filter_service, oom):
    filter_service.classifier.side_effect = [oom, []]
    request = FilterRequest(items=["text at the token limit"])

    with pytest.raises(HTTPException) as exc:
        filter_service.privacy_filter(request)

    assert exc.value.status_code == 503
    response = filter_service.privacy_filter(request)
    assert response.results[0].masked_text == request.items[0]


@pytest.mark.parametrize("status_code", [400, 500])
def test_filter_errors_do_not_log_exception_text(
    filter_service, caplog, monkeypatch, status_code
):
    canary = "private-inference-canary"
    failure = HTTPException(400, canary) if status_code == 400 else RuntimeError(canary)
    filter_service.classifier.side_effect = failure

    # Ray injects the replica instance for ingress routes. Exercise the same
    # app and middleware without starting a cluster or loading the model.
    monkeypatch.setattr(
        serve,
        "get_replica_context",
        lambda: SimpleNamespace(servable_object=filter_service),
    )
    monkeypatch.setattr(env, "MASTER_KEY", "test-key")
    response = TestClient(app).post(
        "/privacy-filter",
        headers={"x-pf-api-key": "test-key"},
        json={"items": [canary]},
    )

    assert response.status_code == status_code
    assert "Privacy Filter request fail" in caplog.text
    assert canary not in caplog.text
