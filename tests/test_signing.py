from exchange_sandbox import signing


def test_canonical_string_layout() -> None:
    canonical = signing.canonical_string(
        1700000000000, "get", "/api/v1/orders/open", [("b", "2"), ("a", "x y")]
    )
    assert canonical == b"1700000000000\nGET\n/api/v1/orders/open\na=x+y&b=2\n"


def test_query_order_does_not_change_signature_and_signature_param_is_ignored() -> None:
    a = signing.sign("s", 1, "GET", "/p", [("a", "1"), ("b", "2")])
    b = signing.sign("s", 1, "GET", "/p", [("b", "2"), ("signature", "zzz"), ("a", "1")])
    assert a == b


def test_known_vector() -> None:
    # Cross-checked with: printf '1700000000000\nPOST\n/api/v1/orders\n\n{"a":1}' \
    #   | openssl dgst -sha256 -hmac demo-secret
    sig = signing.sign("demo-secret", 1700000000000, "POST", "/api/v1/orders", (), b'{"a":1}')
    assert sig == "ad8c549d8ceeefd049422bfac832281a50e217627295872327e11b51dfe9a9fd"
    assert signing.verify(
        "demo-secret", sig.upper(), 1700000000000, "POST", "/api/v1/orders", (), b'{"a":1}'
    )


def test_any_change_breaks_verification() -> None:
    args = ("demo-secret", 1, "POST", "/api/v1/orders", [("x", "1")], b"{}")
    sig = signing.sign(*args)
    assert signing.verify(args[0], sig, *args[1:])
    assert not signing.verify("other-secret", sig, *args[1:])
    assert not signing.verify(args[0], sig, 2, *args[2:])
    assert not signing.verify(args[0], sig, 1, "DELETE", *args[3:])
    assert not signing.verify(args[0], sig, 1, "POST", "/api/v1/orders", [("x", "2")], b"{}")
    assert not signing.verify(args[0], sig, 1, "POST", "/api/v1/orders", [("x", "1")], b"{ }")
