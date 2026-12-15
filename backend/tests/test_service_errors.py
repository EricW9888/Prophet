import httpx

from investos.core.service_errors import describe_failure, service_explanation


def refusal(status, **body):
    request = httpx.Request("GET", "https://service.example.test/v1/models")
    return httpx.HTTPStatusError(
        "refused",
        request=request,
        response=httpx.Response(status, request=request, **body),
    )


def test_a_refusal_names_its_status_and_the_services_words():
    exc = refusal(
        403, json={"error": {"message": "Access denied. Check your network."}}
    )
    assert describe_failure(exc) == (
        'HTTP 403 Forbidden. The service says: "Access denied. Check your network."'
    )


def test_a_refusal_without_words_is_its_status():
    assert describe_failure(refusal(503, content=b"")) == "HTTP 503 Service Unavailable"


def test_anything_shaped_like_a_key_is_masked():
    secret = "sk-" + "A1b2C3d4" * 4
    exc = refusal(401, json={"message": f"Invalid key {secret}"})
    assert secret not in service_explanation(exc.response)
    assert "Invalid key" in describe_failure(exc)


def test_other_failures_keep_their_own_message():
    assert describe_failure(httpx.ConnectError("Connection refused")) == (
        "ConnectError: Connection refused"
    )


def test_an_error_page_is_not_quoted():
    page = b"<!DOCTYPE html><html><body><h1>403 Forbidden</h1></body></html>"
    assert describe_failure(refusal(403, content=page)) == "HTTP 403 Forbidden"


def test_a_quota_refusal_says_which_limit_was_reached():
    # The shape Google's Gemini API returns when a free tier's daily
    # requests for one model are used up.
    exc = refusal(
        429,
        json=[
            {
                "error": {
                    "code": 429,
                    "message": "You exceeded your current quota, please check "
                    "your plan and billing details.",
                    "status": "RESOURCE_EXHAUSTED",
                    "details": [
                        {"@type": "type.googleapis.com/google.rpc.Help", "links": []},
                        {
                            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                            "violations": [
                                {
                                    "description": "Generate content requests per "
                                    "day limit exceeded on Free Tier.",
                                    "quotaValue": "20",
                                }
                            ],
                        },
                        {
                            "@type": "type.googleapis.com/google.rpc.RetryInfo",
                            "retryDelay": "63386s",
                        },
                    ],
                }
            }
        ],
    )
    assert service_explanation(exc.response) == (
        "Generate content requests per day limit exceeded on Free Tier."
    )


def test_a_refusal_without_quota_details_keeps_its_message():
    exc = refusal(
        429,
        json={"error": {"message": "Slow down.", "details": [{"@type": "x.Other"}]}},
    )
    assert service_explanation(exc.response) == "Slow down."
