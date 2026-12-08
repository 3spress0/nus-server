"""Runtime-neutral constants and helpers shared by every backend.

Everything in this module must be importable and executable on **both**
CPython and MicroPython.  Keep it free of CPython-only modules (``uuid``,
``asyncio.wait_for``, dataclasses, typing, ...) and of syntax that the
MicroPython compiler does not understand.

The NUS UUIDs are the ones from Nordic Semiconductor's UART service
definition; they are fixed by the protocol and must never change.
"""

# Version of the *package*.  Kept in a module that both runtimes can import so
# that ``nus_server.__version__`` also works on a Pico.
__version__ = "0.1.0"

# --- Nordic UART Service (NUS) -------------------------------------------------
# Server -> central: TX characteristic, notifications only.
# Central -> server: RX characteristic, write / write-without-response only.
NUS_SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

# --- Defaults -----------------------------------------------------------------
DEFAULT_NAME = "MicroPython NUS"
DEFAULT_MAX_RX_BUFFER = 4096
# 23 byte ATT MTU - 3 byte ATT header.  Conservative, works on every stack.
DEFAULT_MAX_TX_CHUNK = 20

ATT_HEADER_BYTES = 3
DEFAULT_ATT_MTU = 23

# --- Advertising --------------------------------------------------------------
ADV_MAX_PAYLOAD = 31  # legacy advertising payload is 31 bytes in total

# ``memoryview`` is not available on every MicroPython build (it needs the
# "extra features" ROM level), so it is only ever referenced when present.
try:
    _MEMORYVIEW = memoryview
except NameError:  # pragma: no cover - minimal MicroPython builds
    _MEMORYVIEW = None


_ADV_TYPE_FLAGS = 0x01
_ADV_TYPE_UUID128_COMPLETE = 0x07
_ADV_TYPE_NAME = 0x09

# LE General Discoverable Mode + BR/EDR not supported.
_ADV_FLAGS = b"\x06"

# org.bluetooth.characteristic.gap.appearance.xml
GAP_APPEARANCE_GENERIC_COMPUTER = 128


def normalize_bytes(data, what="data"):
    """Return *data* as ``bytes``.

    Accepts ``bytes``, ``bytearray``, ``memoryview`` (where the runtime has
    one), ``str`` (encoded as UTF-8) and other objects supporting the buffer
    protocol.  Raises ``TypeError`` for everything else so a mistake surfaces
    immediately instead of being silently coerced.
    """
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        return data.encode("utf-8")
    if isinstance(data, bytearray):
        return bytes(data)
    if isinstance(data, int):
        # ``bytes(5)`` would silently create five NUL bytes.
        raise TypeError(
            "%s must be bytes, bytearray, memoryview or str, got int" % (what,)
        )
    if _MEMORYVIEW is not None and isinstance(data, _MEMORYVIEW):
        return bytes(data)
    try:
        return bytes(data)
    except (TypeError, ValueError):
        raise TypeError(
            "%s must be bytes, bytearray, memoryview or str, got %r"
            % (what, type(data).__name__)
        ) from None


def iter_chunks(data, chunk):
    """Yield slices of *data* with at most *chunk* bytes each.

    Order is preserved and no byte is ever dropped.  Only short slices are
    created (at most one notification payload), so the copy is negligible even
    on a Pico -- and no ``memoryview`` support is required.
    """
    if chunk < 1:
        raise ValueError("chunk size must be >= 1")
    total = len(data)
    offset = 0
    while offset < total:
        end = offset + chunk
        if end > total:
            end = total
        yield data[offset:end]
        offset = end


def att_payload_size(mtu):
    """Largest notification payload for an ATT MTU, capped at 20 by default."""
    if not mtu or mtu <= ATT_HEADER_BYTES:
        return DEFAULT_MAX_TX_CHUNK
    return mtu - ATT_HEADER_BYTES


def uuid128_le(uuid_str):
    """Return the 16 raw bytes of a 128-bit UUID, little-endian (LE) order.

    That is the byte order used for UUIDs inside advertising payloads.
    """
    hex_digits = uuid_str.replace("-", "")
    if len(hex_digits) != 32:
        raise ValueError("not a 128-bit UUID: %r" % (uuid_str,))
    raw = bytearray(16)
    for index in range(16):
        raw[15 - index] = int(hex_digits[2 * index : 2 * index + 2], 16)
    return bytes(raw)


def normalize_uuid(value):
    """Normalise a UUID-ish value to the canonical lower-case text form."""
    text = str(value).strip().lower()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1]
    return text


def same_uuid(left, right):
    """Compare two UUID-ish values (``UUID`` objects, strings, bytes)."""
    try:
        return normalize_uuid(left) == normalize_uuid(right)
    except Exception:  # noqa: BLE001 - never let UUID comparison crash a callback
        return False


def _ad_field(adv_type, value):
    """Encode one AD structure: length byte, type byte, value."""
    return bytes((len(value) + 1, adv_type)) + bytes(value)


def build_advertising_data(name, include_service_uuid=True, max_len=ADV_MAX_PAYLOAD):
    """Build ``(adv_data, resp_data)`` for the Pico W backend.

    Policy, in order of priority:

    1. The **complete local name** goes into the primary advertising packet, so
       simple (non-active) scanners can already match on ``--name``.  Only a
       name longer than the 31-byte payload is truncated.
    2. The NUS 128-bit service UUID is added to the same packet when it still
       fits (short names), otherwise it moves to the scan response, which every
       active scanner receives.  Discoverability by service UUID is therefore
       preserved without giving up the name.

    Both returned values always fit in ``max_len`` bytes.
    """
    flags = _ad_field(_ADV_TYPE_FLAGS, _ADV_FLAGS)
    name_bytes = name.encode("utf-8")

    uuid_field = b""
    if include_service_uuid:
        uuid_field = _ad_field(_ADV_TYPE_UUID128_COMPLETE, uuid128_le(NUS_SERVICE_UUID))

    adv = bytearray(flags)
    resp = bytearray()

    name_room = max_len - len(flags) - 2  # 2 bytes: length + type of the name field
    if name_room < 0:
        name_room = 0
    if len(name_bytes) > name_room:
        name_bytes = name_bytes[:name_room]
    if name_bytes:
        adv += _ad_field(_ADV_TYPE_NAME, name_bytes)

    if uuid_field:
        if len(adv) + len(uuid_field) <= max_len:
            adv += uuid_field
        elif len(uuid_field) <= max_len:
            resp += uuid_field

    return bytes(adv), bytes(resp)
