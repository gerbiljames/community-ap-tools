"""Reading keys while a live display is on screen, such as a number to stop one generation.

The terminal is switched out of line mode while reading, so typed keys don't echo over the
display; what's typed is shown by the display itself instead. Ctrl-C still interrupts.
"""

from __future__ import annotations

import os
import queue
import select
import sys
import threading
from typing import TextIO

try:
    import termios
    import tty
except ImportError:  # Windows
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

_ENTER = ("\r", "\n")
_BACKSPACE = ("\x7f", "\b")
_ESCAPE = "\x1b"


class NumberPrompt:
    """A one-line prompt that only takes digits: Enter submits, Backspace deletes, Esc clears."""

    MAX_DIGITS = 4

    def __init__(self) -> None:
        self._buffer = ""
        self._submitted: queue.SimpleQueue[int] = queue.SimpleQueue()
        self._lock = threading.Lock()
        # Where we are in an escape sequence, as keys like F5 (ESC [ 1 5 ~) or arrows send: None
        # outside one, "esc" just after ESC, "csi" inside its parameters
        self._escape: str | None = None

    @property
    def buffer(self) -> str:
        with self._lock:
            return self._buffer

    def feed(self, text: str) -> None:
        with self._lock:
            for char in text:
                if self._escape == "esc":
                    if char in "[O":
                        self._escape = "csi"
                        continue
                    self._escape = None  # A lone Esc: the key after it counts as usual
                elif self._escape == "csi":
                    # Parameters and intermediates until the final byte, which is in @ to ~
                    if "@" <= char <= "~":
                        self._escape = None
                    continue
                if char == _ESCAPE:
                    self._buffer = ""
                    self._escape = "esc"
                elif char.isdigit() and char.isascii():
                    if len(self._buffer) < self.MAX_DIGITS:
                        self._buffer += char
                elif char in _BACKSPACE:
                    self._buffer = self._buffer[:-1]
                elif char in _ENTER:
                    if self._buffer:
                        self._submitted.put(int(self._buffer))
                    self._buffer = ""

    def submitted(self) -> list[int]:
        """The numbers entered since the last call."""
        numbers = []
        while True:
            try:
                numbers.append(self._submitted.get_nowait())
            except queue.Empty:
                return numbers


class KeyReader:
    """Feeds the keys typed in the terminal to a prompt, on a thread, while in the `with` block.

    Does nothing when stdin isn't a terminal."""

    def __init__(self, prompt: NumberPrompt, stream: TextIO | None = None):
        self.prompt = prompt
        self._stream = stream or sys.stdin
        self._old: list | None = None
        self._fd: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return self._thread is not None

    def __enter__(self) -> KeyReader:
        if termios is None or tty is None or not self._stream.isatty():
            return self
        fd = self._stream.fileno()
        self._old = termios.tcgetattr(fd)
        self._fd = fd
        # No echo and no line buffering, but Ctrl-C still sends SIGINT
        tty.setcbreak(fd)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(1)
            self._thread = None
        if self._fd is not None and self._old is not None and termios is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)

    def _read(self) -> None:
        assert self._fd is not None
        while not self._stop.is_set():
            ready, _, _ = select.select([self._fd], [], [], 0.1)
            if ready:
                data = os.read(self._fd, 64)
                if not data:
                    return
                self.prompt.feed(data.decode("utf-8", "ignore"))
