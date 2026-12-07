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
