#!/usr/bin/env python3
"""Exercise a multiline paste at an idle Bash prompt after WSM reattaches."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time

PROMPT = b"bash-ready> "
ON = b"\x1b[?2004h"
OFF = b"\x1b[?2004l"


def receive(fd, condition, description):
    data = bytearray()
    deadline = time.monotonic() + 5
    while not condition(data):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise AssertionError(f"timed out waiting for {description}")
        data.extend(os.read(fd, 65536))
    return data


@contextmanager
def viewer(binary, command, env):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 160, 0, 0))

    def setup():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen([binary, command, "paste"], env=env, stdin=slave,
                            stdout=slave, stderr=slave, preexec_fn=setup)
    os.close(slave)
    try:
        yield master, proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        os.close(master)


def ready(data):
    return PROMPT in data and data.rfind(ON) > data.rfind(OFF)


def check(binary):
    with tempfile.TemporaryDirectory(prefix="wsm-paste-") as tmp:
        shell = Path(tmp) / "shell"
        shell.write_text("#!/bin/sh\nexec bash --noprofile --norc -i\n")
        shell.chmod(0o700)
        env = dict(os.environ, SHELL=str(shell), WSM_ROOT=tmp, TERM="xterm-256color",
                   PS1=PROMPT.decode(), INPUTRC="/dev/null", HISTFILE="/dev/null",
                   READ_PROMPT="Dummy value: ")
        try:
            with viewer(binary, "create", env) as (fd, proc):
                receive(fd, ready, "initial Bash prompt")
                os.write(fd, b":\r")
                receive(fd, lambda d: OFF in d and ready(d), "return to Bash")
                os.write(fd, b"\x07")
                receive(fd, lambda d: b"[d]etach" in d, "WSM menu")
                os.write(fd, b"d")
                assert proc.wait(timeout=5) == 0

            with viewer(binary, "attach", env) as (fd, _):
                # A terminal can send paste delimiters only once WSM restores
                # the mode requested by the shell in the previous attachment.
                receive(fd, ready, "reattached prompt with bracketed paste enabled")
                os.write(fd, b'\x1b[200~read -rsp "$READ_PROMPT" TEST_VALUE\r'
                             b'export TEST_VALUE\recho\x1b[201~\r')
                receive(fd, lambda d: b"Dummy value:" in d, "read prompt")
                os.write(fd, b"fixture-123\r")
                data = receive(fd, ready, "shell prompt after silent read")
                assert b"fixture-123" not in data, "silent read echoed its input"
                os.write(fd, b'printenv TEST_VALUE > "$WSM_ROOT/result"\r')
                receive(fd, lambda d: OFF in d and ready(d), "printenv completion")
                assert (Path(tmp) / "result").read_bytes() == b"fixture-123\n"
        finally:
            subprocess.run([binary, "kill", "-f", "paste"], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
    print("WSM reattach: multiline paste waited for silent input and exported it")
