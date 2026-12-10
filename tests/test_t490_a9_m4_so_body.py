"""TASKS-490 A9, VM3 485 m4: the sales-order webhook answers 400 with no
row to a validly signed body that is not a JSON object.

Uses the ``fw`` fixture of tests/test_t475e_r2_so_webhook.py (frappe mocked,
the body and the signature in process; no socket)."""

import json

import pytest
from test_t475e_r2_so_webhook import _handler, _nothing_else, _sign, fw  # noqa: F401

NOT_AN_OBJECT = {"status": "refused", "reason": "body is not a JSON object"}


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"{",
        b"[1, 2]",
        b'"a string"',
        b"42",
        b"null",
        b"true",
        json.dumps([{"event": "sales_order_submit", "name": "SO-X"}]).encode(),
    ],
    ids=[
        "empty",
        "text",
        "broken",
        "list",
        "string",
        "number",
        "null",
        "bool",
        "list-of-event",
    ],
)
def test_signed_but_not_an_object_is_400_with_no_row(fw, body):  # noqa: F811
    fw._r2["state"]["body"] = body
    fw._r2["headers"]["X-Signature"] = _sign(body)
    assert _handler() == NOT_AN_OBJECT
    assert fw.local.response["http_status_code"] == 400
    assert not fw.log_error.called and not fw._r2["rows"].log_error.called
    assert not fw.msgprint.called and not fw.throw.called
    assert fw.local.message_log == []
    assert not fw.get_doc.called and not fw.db.commit.called


def test_unsigned_not_an_object_is_still_401_first(fw):  # noqa: F811
    fw._r2["state"]["body"] = b"[1]"
    assert _handler() == {"status": "refused", "reason": "invalid signature"}
    assert fw.local.response["http_status_code"] == 401
    _nothing_else(fw)


def test_an_object_is_processed_as_before(fw):  # noqa: F811
    assert _handler() == {"status": "processed"}
    assert "http_status_code" not in fw.local.response


def test_the_real_parser_raises_a_value_error():
    """Frappe 16's ``parse_json`` is ``orjson.loads``; its error is a
    ValueError, which the handler catches."""
    orjson = pytest.importorskip("orjson")
    assert issubclass(orjson.JSONDecodeError, ValueError)
    with pytest.raises(ValueError):
        orjson.loads(b"not json")
