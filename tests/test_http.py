from __future__ import annotations

import pytest

from nx2flow_posters.http import HttpClient, NetworkError, Response, quote


def test_get_retries_transient_errors_then_succeeds():
    sleeps: list[float] = []
    client = HttpClient(retries=3, backoff=0.5, sleep=sleeps.append)
    outcomes = [
        NetworkError("timed out"),
        Response(status=503, headers={"retry-after": "1"}),
        Response(status=200, body=b"ok"),
    ]

    def once(url, headers, limit):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client._once = once  # type: ignore[method-assign]
    response = client.get("https://example.test/x")
    assert response.status == 200 and response.body == b"ok"
    assert outcomes == []
    # Backoff before retry 1, then after 503 a small Retry-After plus backoff before retry 2.
    assert sleeps and all(s <= 5.0 for s in sleeps)


def test_get_does_not_retry_404_and_gives_up_after_retries():
    calls = 0

    def once(url, headers, limit):
        nonlocal calls
        calls += 1
        return Response(status=404)

    client = HttpClient(retries=3, backoff=0.01, sleep=lambda s: None)
    client._once = once  # type: ignore[method-assign]
    assert client.get("https://example.test/missing").status == 404
    assert calls == 1

    calls = 0

    def always_502(url, headers, limit):
        nonlocal calls
        calls += 1
        return Response(status=502)

    client._once = always_502  # type: ignore[method-assign]
    with pytest.raises(NetworkError, match="HTTP 502"):
        client.get("https://example.test/bad")
    assert calls == 3


def test_get_json_errors():
    client = HttpClient(retries=1)
    client._once = lambda url, headers, limit: Response(status=200, body=b"{not json")  # type: ignore[method-assign]
    with pytest.raises(NetworkError, match="invalid JSON"):
        client.get_json("https://example.test/j")
    client._once = lambda url, headers, limit: Response(status=200, body=b'{"a": 1}')  # type: ignore[method-assign]
    assert client.get_json("https://example.test/j") == {"a": 1}
    client._once = lambda url, headers, limit: Response(status=500, body=b"boom")  # type: ignore[method-assign]
    with pytest.raises(NetworkError, match="HTTP 500"):
        client.get_json("https://example.test/j")
    assert quote("a b/c") == "a%20b%2Fc"


def test_certificates_are_checked_against_the_computers_roots_and_the_one_windows_may_lack():
    import ssl

    from nx2flow_posters.certificates import STARFIELD_ROOT_G2, https_context

    context = https_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert ssl.PEM_cert_to_DER_cert(STARFIELD_ROOT_G2) in context.get_ca_certs(binary_form=True)
