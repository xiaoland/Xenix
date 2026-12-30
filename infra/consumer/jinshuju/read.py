"""Pass a one-line request to the socket-activated viewer. Never persist receipts."""
import os
import socket
import sys

with socket.socket(socket.AF_UNIX) as connection:
    connection.settimeout(68)
    connection.connect("/run/xenix-jsj-viewer.sock")
    connection.sendall((os.environ["JSJ_FORM"] + " " + sys.argv[1] + "\n").encode("ascii"))
    data = connection.makefile("rb").read()
    if not data.endswith(b"\n"):
        raise SystemExit("JSJ reader unavailable")
    sys.stdout.buffer.write(data)
