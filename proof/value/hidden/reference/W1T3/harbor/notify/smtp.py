import socket

from harbor.notify.wire import send_one


def send_batch(messages, port):
    ok = 0
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        for m in messages:
            ok += send_one(s, m["to"], m["body"])
    return ok
