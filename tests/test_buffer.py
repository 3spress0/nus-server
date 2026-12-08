"""Tests for the shared byte-stream buffer (runtime independent)."""

import pytest

from nus_server._stream import ByteStream


class TestAppendAndRead:
    def test_empty_buffer(self):
        stream = ByteStream(16)
        assert stream.any() == 0
        assert stream.read() == b""
        assert stream.readline() == b""
        assert stream.has_line() is False

    def test_read_all(self):
        stream = ByteStream(64)
        stream.append(b"hello")
        assert stream.read() == b"hello"
        assert stream.any() == 0

    def test_read_partial_keeps_rest_in_order(self):
        stream = ByteStream(64)
        stream.append(b"abcdef")
        assert stream.read(2) == b"ab"
        assert stream.read(10) == b"cdef"
        assert stream.any() == 0

    def test_read_zero(self):
        stream = ByteStream(8)
        stream.append(b"abc")
        assert stream.read(0) == b""
        assert stream.any() == 3

    def test_negative_size_rejected(self):
        with pytest.raises(ValueError):
            ByteStream(8).read(-1)

    def test_appends_are_concatenated(self):
        stream = ByteStream(64)
        for piece in (b"one", b"two", b"three"):
            stream.append(piece)
        assert stream.read() == b"onetwothree"

    def test_memoryview_input(self):
        stream = ByteStream(64)
        stream.append(memoryview(b"xyz"))
        assert stream.read() == b"xyz"

    def test_invalid_max_buffer(self):
        with pytest.raises(ValueError):
            ByteStream(0)


class TestOverflow:
    def test_oldest_bytes_are_dropped(self):
        stream = ByteStream(8)
        stream.append(b"12345678")
        stream.append(b"90")
        assert stream.read() == b"34567890"
        assert stream.dropped == 2

    def test_oversized_single_write_keeps_the_tail(self):
        stream = ByteStream(4)
        stream.append(b"0123456789")
        assert stream.read() == b"6789"
        # Every byte that did not fit is accounted for, none vanish silently.
        assert stream.dropped == 6

    def test_dropped_counter_accumulates(self):
        stream = ByteStream(4)
        stream.append(b"aaaa")
        stream.append(b"bb")
        stream.append(b"cc")
        assert stream.dropped == 4
        assert stream.any() == 4

    def test_stats(self):
        stream = ByteStream(4)
        stream.append(b"abcdef")
        buffered, dropped, total = stream.stats()
        assert buffered == 4
        assert total == 6
        assert dropped == 2

    def test_clear_resets_data_but_not_counters(self):
        stream = ByteStream(4)
        stream.append(b"abcdef")
        stream.clear()
        assert stream.any() == 0
        assert stream.dropped == 2


class TestLineFraming:
    def test_single_line(self):
        stream = ByteStream(64)
        stream.append(b"hello\n")
        assert stream.has_line()
        assert stream.readline() == b"hello\n"
        assert stream.any() == 0

    def test_two_lines_returned_one_at_a_time(self):
        stream = ByteStream(64)
        stream.append(b"one\ntwo\n")
        assert stream.readline() == b"one\n"
        assert stream.readline() == b"two\n"

    def test_partial_line_is_not_returned(self):
        stream = ByteStream(64)
        stream.append(b"incomplete")
        assert stream.has_line() is False
        assert stream.readline() == b""
        assert stream.any() == 10

    def test_line_reconstructed_from_many_packets(self):
        stream = ByteStream(64)
        for chunk in (b"hel", b"lo ", b"wor", b"ld", b"\n"):
            stream.append(chunk)
        assert stream.readline() == b"hello world\n"

    def test_crlf_kept_as_one_terminator(self):
        stream = ByteStream(64)
        stream.append(b"line\r\n")
        assert stream.readline() == b"line\r\n"
        assert stream.any() == 0

    def test_crlf_split_across_packets(self):
        stream = ByteStream(64)
        stream.append(b"line\r")
        assert stream.has_line() is False  # could still become \r\n
        stream.append(b"\nnext")
        assert stream.readline() == b"line\r\n"
        assert stream.read() == b"next"

    def test_lone_cr_terminates(self):
        stream = ByteStream(64)
        stream.append(b"a\rb")
        assert stream.readline() == b"a\r"
        assert stream.read() == b"b"

    def test_empty_line(self):
        stream = ByteStream(64)
        stream.append(b"\n\n")
        assert stream.readline() == b"\n"
        assert stream.readline() == b"\n"

    def test_binary_payload_with_newlines(self):
        stream = ByteStream(64)
        payload = b"\x00\x01\n\xff\n"
        stream.append(payload)
        assert stream.readline() == b"\x00\x01\n"
        assert stream.readline() == b"\xff\n"

    def test_long_line_longer_than_buffer_loses_its_oldest_bytes(self):
        stream = ByteStream(16)
        stream.append(b"0123456789")
        stream.append(b"abcdefghij\n")  # 11 bytes -> 5 overflow bytes
        line = stream.readline()
        assert line.endswith(b"\n")
        assert stream.dropped == 5
        # The newest bytes -- the terminator included -- are always kept.
        assert b"abcdefghij" in line

    def test_peek_does_not_consume(self):
        stream = ByteStream(64)
        stream.append(b"abc")
        assert stream.peek() == b"abc"
        assert stream.any() == 3
