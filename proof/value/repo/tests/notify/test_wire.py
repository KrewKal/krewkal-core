import socket

from harbor.notify.wire import send_one


def test_send_one(relay_port, mail_relay):
    with socket.create_connection(("127.0.0.1", relay_port)) as s:
        assert send_one(s, "ana@example.com", "hello\n.dot line")
    assert mail_relay.received == [{"to": "ana@example.com", "body": "hello\n.dot line", "ok": True}]
