"""MT-B: the single-owner settlement path must not trust a caller's IDs."""

import pytest

from tests.test_billing import _usage_values


def test_original_hold_required_for_settlement(db, monkeypatch):
    owner, other = db.issue_key(), db.issue_key()
    cid = owner.customer_id
    rid = "req_mt_b_owner"
    assert db.balances(lambda repo: repo.hold(rid, cid, 500)).ok
    before = [db.balance(c) for c in (cid, other.customer_id)]
    values = _usage_values(rid, cid, owner.key_id)
    for target, payload in (
        (other.customer_id, _usage_values(rid, other.customer_id, other.key_id)),
        (cid, dict(values, key_id=other.key_id)),
        (cid, dict(values, customer_id=other.customer_id)),
        (cid, dict(values, request_id="req_other")),
    ):
        with pytest.raises(ValueError, match="settlement scope mismatch"):
            db.balances(lambda repo, c=target, v=payload: repo.settle(rid, c, 474, v))
    with monkeypatch.context() as env:
        env.delenv("MT_ISOLATED_TENANT_ID")
        assert not db.balances(lambda repo: repo.held_holds())
        assert not db.balances(lambda repo: repo.release_hold(rid))
        assert not db.balances(lambda repo: repo.hold("req_unknown", cid, 1)).ok
        with pytest.raises(ValueError, match="settlement scope mismatch"):
            db.balances(lambda repo: repo.settle(rid, cid, 474, values))
    assert before == [db.balance(c) for c in (cid, other.customer_id)]
    assert db.balances(lambda repo: repo.settle(rid, cid, 474, values)).charged_micro == 474
    assert db.balance(cid).reserved_micro == 0
