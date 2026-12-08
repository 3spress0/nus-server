"""Byte-stream buffering shared by all backends.

The class in this module is deliberately import-free: it works identically on
CPython and MicroPython and contains no runtime-specific code.  Both the Pico
and the desktop implementations use it as their receive buffer, which means
``read()``, ``readline()`` and ``any()`` behave the same everywhere.

Only the most portable language subset is used on purpose: no ``memoryview``,
no slice assignment and no ``del buffer[i:j]`` (some minimal MicroPython builds
do not implement them), no regular expressions.

Framing rules (documented behaviour of the public API)
-----------------------------------------------------
* The buffer is a plain byte stream: BLE write boundaries are irrelevant.
* ``readline()`` returns exactly one line *including* its terminator.
  ``\\r\\n`` counts as a single terminator; a lone ``\\r`` or ``\\n`` also ends a
  line.  If several lines are buffered, only the first one is returned and the
  rest stays in the buffer.
* When the buffer is full (``max_buffer`` bytes) the **oldest** bytes are
  dropped.  The number of dropped bytes is counted in ``dropped`` so an
  application can detect the overflow instead of silently losing data.  The
  newest data -- the only data a central can still be waiting for -- is kept.
"""


class ByteStream:
    """A bounded FIFO byte buffer with line framing."""

    __slots__ = ("_buf", "max_buffer", "dropped", "total_received")

    def __init__(self, max_buffer=4096):
        max_buffer = int(max_buffer)
        if max_buffer < 1:
            raise ValueError("max_buffer must be >= 1")
        self._buf = bytearray()
        self.max_buffer = max_buffer
        #: Number of bytes discarded because the buffer overflowed.
        self.dropped = 0
        #: Number of bytes ever appended (including dropped ones).
        self.total_received = 0

    # -- writing -----------------------------------------------------------
    def append(self, data):
        """Append *data* (bytes-like), dropping the oldest bytes if needed."""
        if not data:
            return 0
        length = len(data)
        self.total_received += length

        if length >= self.max_buffer:
            # Even on its own the new data does not fit: keep only its tail,
            # drop everything older, and account for every lost byte.
            keep_from = length - self.max_buffer
            self.dropped += len(self._buf) + keep_from
            self._buf = bytearray(data[keep_from:])
            return length

        overflow = len(self._buf) + length - self.max_buffer
        if overflow > 0:
            self.dropped += overflow
            self._buf = bytearray(self._buf[overflow:])
        self._buf.extend(data)
        return length

    def clear(self):
        """Drop all buffered data without touching the overflow counter."""
        self._buf = bytearray()

    # -- reading -----------------------------------------------------------
    def __len__(self):
        return len(self._buf)

    def any(self):
        """Number of bytes currently buffered."""
        return len(self._buf)

    def read(self, size=None):
        """Remove and return up to *size* bytes (all buffered bytes if None)."""
        if size is None:
            size = len(self._buf)
        else:
            size = int(size)
            if size < 0:
                raise ValueError("size must be >= 0")
        if size >= len(self._buf):
            out = bytes(self._buf)
            self._buf = bytearray()
            return out
        out = bytes(self._buf[:size])
        self._buf = bytearray(self._buf[size:])
        return out

    def peek(self):
        """Return the buffered bytes without consuming them."""
        return bytes(self._buf)

    def find_line_end(self):
        """Index just past the first terminator, or -1 when no full line yet."""
        buf = self._buf
        for index in range(len(buf)):
            if buf[index] == 0x0A:  # \n
                return index + 1
            if buf[index] == 0x0D:  # \r
                if index + 1 >= len(buf):
                    # A trailing "\r" might be the first half of "\r\n";
                    # wait for one more byte instead of splitting the pair.
                    return -1
                if buf[index + 1] == 0x0A:
                    return index + 2
                return index + 1
        return -1

    def readline(self):
        """Pop one complete line (terminator included) or return ``b""``."""
        end = self.find_line_end()
        if end < 0:
            return b""
        out = bytes(self._buf[:end])
        self._buf = bytearray(self._buf[end:])
        return out

    def has_line(self):
        """True when at least one complete line is buffered."""
        return self.find_line_end() >= 0

    # -- introspection -----------------------------------------------------
    def stats(self):
        """``(buffered, dropped, total_received)`` -- handy for diagnostics."""
        return (len(self._buf), self.dropped, self.total_received)
