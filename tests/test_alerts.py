import pytest

from datatools.alerts import Outbox
from datatools.db import Database
from datatools.ledger import Conflict
from tests.test_delivery import alert_batch


@pytest.fixture
def outbox(backend):
    db = Database(**backend)
    pub, ticket, batch = alert_batch(db)
    pub.commit(ticket, batch)
    return Outbox(db)


def test_c14_unknown_wrong_and_duplicate_receipts(outbox):
    received = []

    def send(msg):
        received.append(msg)
        raise TimeoutError("simulated delivery without receipt")

    with pytest.raises(TimeoutError):
        outbox.dispatch(send)
    assert len(received) == 1
    message = received[0]
    uid = message["uid"]
    assert message["ioc"] == "x" and message["topic"] == "notifications"
    assert outbox.get(uid)["status"] == "unknown"
    assert outbox.dispatch(send) is None
    with pytest.raises(Conflict):
        outbox.acknowledge(uid, "other")
    assert outbox.get(uid)["status"] == "unknown"
    with pytest.raises(Conflict):
        outbox.retry(uid, send, idempotent=False)
    assert len(received) == 1

    def again(msg):
        assert msg["uid"] == uid
        return uid

    assert outbox.retry(uid, again, idempotent=True) == uid
    assert outbox.get(uid)["status"] == "acknowledged"
    outbox.acknowledge(uid, uid)
    assert outbox.get(uid)["attempts"] == 2
    with pytest.raises(Conflict):
        outbox.retry(uid, send, idempotent=True)


def test_c14_sending_does_not_equal_consumption(outbox):
    sent = []
    uid = outbox.dispatch(sent.append)
    assert sent[0]["uid"] == uid
    assert outbox.get(uid)["status"] == "unknown"
    outbox.acknowledge(uid, uid)
    assert outbox.get(uid)["status"] == "acknowledged"
