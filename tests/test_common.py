"""Tests for the runtime-neutral helpers in ``nus_server._common``."""

import pytest

from nus_server import _common as common


class TestUUIDs:
    def test_nordic_uuids_are_exact(self):
        assert common.NUS_SERVICE_UUID == "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
        assert common.NUS_RX_UUID == "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
        assert common.NUS_TX_UUID == "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

    def test_uuid128_le_byte_order(self):
        raw = common.uuid128_le("6e400001-b5a3-f393-e0a9-e50e24dcca9e")
        assert len(raw) == 16
        # 128-bit UUIDs are stored little-endian in advertising payloads: the
        # byte order is the reverse of the textual form.
        assert raw == bytes.fromhex(
            "9ecadc240ee5a9e093f3a3b50100406e"
        )  # == uuid.UUID(x).bytes reversed

    def test_uuid128_le_roundtrip(self):
        text = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
        raw = common.uuid128_le(text)
        hexed = "".join("%02x" % b for b in reversed(raw))
        assert (
            hexed[0:8]
            + "-"
            + hexed[8:12]
            + "-"
            + hexed[12:16]
            + "-"
            + hexed[16:20]
            + "-"
            + hexed[20:32]
        ) == text

    def test_uuid128_le_rejects_short_uuid(self):
        with pytest.raises(ValueError):
            common.uuid128_le("180d")

    def test_same_uuid_across_representations(self):
        import uuid

        assert common.same_uuid(uuid.UUID(common.NUS_RX_UUID), common.NUS_RX_UUID)
        assert common.same_uuid(common.NUS_RX_UUID.upper(), common.NUS_RX_UUID)
        assert common.same_uuid("{%s}" % common.NUS_RX_UUID, common.NUS_RX_UUID)
        assert not common.same_uuid(common.NUS_TX_UUID, common.NUS_RX_UUID)
        assert not common.same_uuid(None, common.NUS_RX_UUID)


class TestAdvertisingData:
    def _fields(self, payload):
        index = 0
        fields = []
        while index < len(payload):
            length = payload[index]
            fields.append((payload[index + 1], payload[index + 2 : index + 1 + length]))
            index += 1 + length
        return fields

    def test_short_name_and_uuid_fit_in_one_packet(self):
        adv, resp = common.build_advertising_data("nus")
        assert len(adv) <= 31
        assert resp == b""
        types = [field[0] for field in self._fields(adv)]
        assert 0x01 in types  # flags
        assert 0x09 in types  # complete local name
        assert 0x07 in types  # complete 128-bit service UUID

    def test_name_is_preserved(self):
        adv, _ = common.build_advertising_data("sensor one")
        names = [value for kind, value in self._fields(adv) if kind == 0x09]
        assert names == [b"sensor one"]

    def test_full_name_survives_even_when_the_uuid_must_move(self):
        # Names up to 26 bytes always fit next to the flags.
        name = "a" * 26
        adv, resp = common.build_advertising_data(name)
        names = [value for kind, value in self._fields(adv) if kind == 0x09]
        assert names == [name.encode()]
        assert [kind for kind, _ in self._fields(resp)] == [0x07]

    def test_service_uuid_is_the_nus_service(self):
        adv, _ = common.build_advertising_data("x")
        uuids = [value for kind, value in self._fields(adv) if kind == 0x07]
        assert uuids == [common.uuid128_le(common.NUS_SERVICE_UUID)]

    def test_long_name_is_truncated_and_uuid_moves_to_scan_response(self):
        adv, resp = common.build_advertising_data("a-very-long-device-name-1234")
        assert len(adv) <= 31
        assert len(resp) <= 31
        types = [kind for kind, _ in self._fields(adv)]
        assert 0x09 in types
        assert 0x07 not in types
        assert [kind for kind, _ in self._fields(resp)] == [0x07]

    def test_very_long_name_is_truncated_but_still_valid(self):
        adv, resp = common.build_advertising_data("n" * 200)
        assert len(adv) <= 31
        assert len(resp) <= 31
        # Every AD structure must be well formed.
        for payload in (adv, resp):
            index = 0
            while index < len(payload):
                index += 1 + payload[index]
            assert index == len(payload)

    def test_uuid_can_be_omitted(self):
        adv, resp = common.build_advertising_data("dev", include_service_uuid=False)
        assert resp == b""
        assert [kind for kind, _ in self._fields(adv)] == [0x01, 0x09]

    def test_utf8_name_is_not_split_in_the_middle_of_a_sequence(self):
        adv, resp = common.build_advertising_data("naïve-café-sensor-one")
        names = [value for kind, value in self._fields(adv) if kind == 0x09]
        assert names
        names[0].decode("utf-8")  # must not raise


class TestNormalizeBytes:
    def test_bytes(self):
        assert common.normalize_bytes(b"abc") == b"abc"

    def test_bytearray(self):
        assert common.normalize_bytes(bytearray(b"abc")) == b"abc"

    def test_memoryview(self):
        assert common.normalize_bytes(memoryview(b"abc")) == b"abc"

    def test_str_is_utf8(self):
        assert common.normalize_bytes("héllo") == b"h\xc3\xa9llo"

    def test_invalid_type(self):
        with pytest.raises(TypeError):
            common.normalize_bytes(42)

    def test_none_is_rejected(self):
        with pytest.raises(TypeError):
            common.normalize_bytes(None)


class TestChunking:
    def test_chunks_cover_payload_in_order(self):
        data = bytes(range(200))
        chunks = list(common.iter_chunks(data, 20))
        assert len(chunks) == 10
        assert b"".join(bytes(chunk) for chunk in chunks) == data

    def test_last_chunk_is_short(self):
        chunks = [bytes(chunk) for chunk in common.iter_chunks(b"abcdefg", 4)]
        assert chunks == [b"abcd", b"efg"]

    def test_zero_chunk_rejected(self):
        with pytest.raises(ValueError):
            list(common.iter_chunks(b"abc", 0))

    def test_empty_payload(self):
        assert list(common.iter_chunks(b"", 20)) == []

    def test_att_payload_size(self):
        assert common.att_payload_size(23) == 20
        assert common.att_payload_size(247) == 244
        assert common.att_payload_size(0) == 20
        assert common.att_payload_size(None) == 20
