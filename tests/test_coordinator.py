"""
Tests for Solvis Modbus Coordinator

Version: v2.1.0
"""

from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusError,
    ModbusTimeoutError,
    ServerDeviceFailureError,
)
import pytest

from custom_components.solvis_leo.coordinator import SolvisModbusCoordinator
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from tests.dummies import DummyEntity, DummyEntityRegistry, DummyRegister


@pytest.fixture
def patch_registers(monkeypatch):
    dummy_register = DummyRegister(
        name="dummy_sensor",
        address=100,
        poll_rate=0,  # DEFAULT_POLL_GROUP
        poll_time=0,  # it's polling time!
        reg=1,  # read input register
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])
    return dummy_register


@pytest.mark.asyncio
async def test_async_update_data_success(dummy_coordinator, patch_registers):
    data = await dummy_coordinator._async_update_data()

    assert "dummy_sensor" in data
    assert data["dummy_sensor"] == 123


@pytest.mark.asyncio
async def test_async_update_data_skip_poll_rate(dummy_coordinator, monkeypatch):
    dummy_register = DummyRegister(
        name="slow_sensor",
        address=200,
        poll_rate=0,  # DEFAULT_POLL_GROUP
        poll_time=5,  # no polling time
        reg=1,
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])
    dummy_coordinator.poll_rate_high = 2
    dummy_coordinator._poll_remaining["slow_sensor"] = 5
    data = await dummy_coordinator._async_update_data()

    assert "slow_sensor" not in data
    assert dummy_coordinator._poll_remaining["slow_sensor"] == 3


@pytest.mark.asyncio
async def test_block_read_uint32_uses_csv_word_order(dummy_coordinator, monkeypatch):
    """32768 is the low word, 32769 the high word (order per the SC3 GLT CSV)."""
    reg = DummyRegister(name="controller_unix_time", address=32768, poll_rate=0, poll_time=0, reg=1, multiplier=1)
    reg.count = 2
    reg.datatype = "UINT32"
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    # 1755028224 = 0x689B9B00 -> low word 0x9B00, high word 0x689B
    requested = {}

    async def read(address, count=1):
        requested["address"], requested["count"] = address, count
        return [0x9B00, 0x689B]

    dummy_coordinator.modbus.read_input_registers = read

    data = await dummy_coordinator._async_update_data()

    assert requested == {"address": 32768, "count": 2}  # one request, not two
    assert data["controller_unix_time"] == 1755028224  # low word first
    assert data["controller_unix_time"] != (0x9B00 << 16) | 0x689B


@pytest.mark.asyncio
async def test_block_read_without_datatype_keeps_raw_words(dummy_coordinator, monkeypatch):
    """A block without a combining datatype is kept as unsigned words (weekly schedules)."""
    reg = DummyRegister(name="schedule", address=34048, poll_rate=0, poll_time=0, reg=2, multiplier=1)
    reg.count = 42
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    words = list(range(42))

    async def read(address, count=1):
        assert count == 42
        return words

    dummy_coordinator.modbus.read_holding_registers = read

    data = await dummy_coordinator._async_update_data()

    assert data["schedule"] == tuple(words)


@pytest.mark.asyncio
async def test_short_block_read_is_skipped(dummy_coordinator, monkeypatch):
    """A truncated block must not be silently interpreted as a valid value."""
    reg = DummyRegister(name="controller_unix_time", address=32768, poll_rate=0, poll_time=0, reg=1, multiplier=1)
    reg.count = 2
    reg.datatype = "UINT32"
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    async def read(address, count=1):
        return [0x9B00]  # only one word came back

    dummy_coordinator.modbus.read_input_registers = read

    data = await dummy_coordinator._async_update_data()

    assert "controller_unix_time" not in data
    assert dummy_coordinator._register_failures[32768] == 1


@pytest.mark.asyncio
async def test_single_register_still_reads_count_one(dummy_coordinator, patch_registers):
    """The default path must be untouched: count=1, signed INT16."""
    requested = {}
    real = dummy_coordinator.modbus.read_input_registers

    async def read(address, count=1):
        requested["count"] = count
        return await real(address=address, count=count)

    dummy_coordinator.modbus.read_input_registers = read

    data = await dummy_coordinator._async_update_data()

    assert requested["count"] == 1
    assert data["dummy_sensor"] == 123


@pytest.mark.asyncio
async def test_illegal_data_address_does_not_fail_update(dummy_coordinator, patch_registers, monkeypatch):
    """A register the device does not implement must not take the whole poll down."""
    good = DummyRegister(name="good_sensor", address=100, poll_rate=0, poll_time=0, reg=1, multiplier=1.0)
    missing = DummyRegister(name="missing_sensor", address=33045, poll_rate=0, poll_time=0, reg=1, multiplier=1.0)
    missing_alias = DummyRegister(name="missing_alias", address=33045, poll_rate=0, poll_time=0, reg=1, multiplier=1.0)
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [missing, missing_alias, good])

    real_read = dummy_coordinator.modbus.read_input_registers

    async def read(address, count=1):
        if address == 33045:
            raise IllegalDataAddressError(2)
        return await real_read(address=address, count=count)

    dummy_coordinator.modbus.read_input_registers = read

    data = await dummy_coordinator._async_update_data()

    assert "good_sensor" in data  # the healthy register still made it through
    assert "missing_sensor" not in data
    assert "missing_alias" not in data
    assert dummy_coordinator._register_failures[33045] == 1


@pytest.mark.asyncio
async def test_illegal_data_address_is_retried(dummy_coordinator, monkeypatch):
    """A rejected address must be requested again on its next poll."""
    missing = DummyRegister(name="missing_sensor", address=33045, poll_rate=2, poll_time=0, reg=1, multiplier=1.0)
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [missing])

    attempts = []

    async def read(address, count=1):
        attempts.append(address)
        raise IllegalDataAddressError(2)

    dummy_coordinator.modbus.read_input_registers = read

    await dummy_coordinator._async_update_data()
    await dummy_coordinator._async_update_data()

    assert attempts == [33045, 33045]


@pytest.mark.asyncio
async def test_other_modbus_errors_are_skipped(dummy_coordinator, monkeypatch):
    """An SC3 failure response must only cost its own register."""
    reg = DummyRegister(name="broken", address=100, poll_rate=0, poll_time=0, reg=1, multiplier=1.0)
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    async def read(address, count=1):
        raise ServerDeviceFailureError(4)

    dummy_coordinator.modbus.read_input_registers = read

    assert await dummy_coordinator._async_update_data() == {}
    assert dummy_coordinator._register_failures[100] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_response", [None, [], ["bad"], [70000], [True]])
async def test_async_update_data_invalid_response(dummy_coordinator, monkeypatch, bad_response):
    dummy_register = DummyRegister(
        name="invalid_sensor",
        address=300,
        poll_rate=0,
        poll_time=0,
        reg=1,
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])

    async def invalid_read(address, count):
        return bad_response

    dummy_coordinator.modbus.read_input_registers = invalid_read

    assert await dummy_coordinator._async_update_data() == {}
    assert dummy_coordinator._register_failures[300] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ModbusError("Test modbus error"), ModbusTimeoutError("timeout")])
async def test_async_update_data_modbus_exception(dummy_coordinator, monkeypatch, error):
    dummy_register = DummyRegister(
        name="error_sensor",
        address=400,
        poll_rate=0,
        poll_time=0,
        reg=1,
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])

    async def raise_exception(address, count):
        raise error

    dummy_coordinator.modbus.read_input_registers = raise_exception

    assert await dummy_coordinator._async_update_data() == {}
    assert dummy_coordinator._register_failures[400] == 1


@pytest.mark.asyncio
async def test_poll_rate_slow_reset(dummy_coordinator, monkeypatch):
    dummy_register = DummyRegister(
        name="slow_sensor_reset",
        address=250,
        poll_rate=1,  # SLOW_POLL_GROUP
        poll_time=0,  # reset: <= 0
        reg=1,  # Input
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])
    data = await dummy_coordinator._async_update_data()
    assert "slow_sensor_reset" in data
    assert dummy_coordinator._poll_remaining["slow_sensor_reset"] == dummy_coordinator.poll_rate_slow


@pytest.mark.asyncio
async def test_poll_rate_default_reset(dummy_coordinator, monkeypatch):
    dummy_register = DummyRegister(
        name="default_sensor_reset",
        address=350,
        poll_rate=0,  # DEFAULT_POLL_GROUP
        poll_time=0,  # reset: <= 0
        reg=1,  # Input
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])
    data = await dummy_coordinator._async_update_data()
    assert "default_sensor_reset" in data
    assert dummy_coordinator._poll_remaining["default_sensor_reset"] == dummy_coordinator.poll_rate_default


def test_poll_countdowns_are_coordinator_local(dummy_coordinator):
    another_coordinator = SolvisModbusCoordinator(
        dummy_coordinator.hass,
        dummy_coordinator.config_entry,
    )

    dummy_coordinator._poll_remaining["slow_sensor"] = 300

    assert another_coordinator._poll_remaining == {}


@pytest.mark.asyncio
async def test_poll_reads_at_the_exact_interval_boundary(dummy_coordinator, monkeypatch):
    register = DummyRegister(
        name="default_sensor",
        address=350,
        poll_rate=0,
        reg=1,
        multiplier=1.0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [register])
    dummy_coordinator._poll_remaining[register.name] = dummy_coordinator.poll_rate_high

    data = await dummy_coordinator._async_update_data()

    assert data[register.name] == 123
    assert dummy_coordinator._poll_remaining[register.name] == dummy_coordinator.poll_rate_default


@pytest.mark.asyncio
async def test_skip_disabled_entity(dummy_coordinator, monkeypatch):
    dummy_register = DummyRegister(
        name="disabled_sensor",
        address=500,
        poll_rate=0,
        poll_time=0,
        reg=1,
        multiplier=1.0,
        absolute_value=False,
        byte_swap=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [dummy_register])
    entity_id = "sensor.mein_sensor"
    dummy_registry = DummyEntityRegistry({entity_id: DummyEntity("500_disabled_sensor", entity_id, disabled=True)})
    monkeypatch.setattr(er, "async_get", lambda hass: dummy_registry)
    reads = []

    async def read(address, count):
        reads.append(address)
        return [123]

    dummy_coordinator.modbus.read_input_registers = read
    data = await dummy_coordinator._async_update_data()

    assert dummy_register.name not in data
    assert reads == []


@pytest.mark.asyncio
async def test_connection_error_fails_update_with_host_and_port(dummy_coordinator, monkeypatch, patch_registers):
    async def lose_connection(address, count):
        raise ModbusConnectionError("Connection refused")

    dummy_coordinator.modbus.read_input_registers = lose_connection

    with pytest.raises(UpdateFailed, match=r"127\.0\.0\.1:502.*Connection refused"):
        await dummy_coordinator._async_update_data()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_word", "byte_swap", "expected"),
    [
        (40000, False, 40000),
        (0x409C, True, 40000),
    ],
)
async def test_uint16_decoding_preserves_unsigned_range(dummy_coordinator, monkeypatch, raw_word, byte_swap, expected):
    reg = DummyRegister(
        name="unsigned_sensor",
        address=2816,
        poll_rate=0,
        poll_time=0,
        reg=2,
        multiplier=1,
        datatype="UINT16",
        byte_swap=byte_swap,
        suggested_precision=0,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    async def read(address, count=1):
        return [raw_word]

    dummy_coordinator.modbus.read_holding_registers = read

    data = await dummy_coordinator._async_update_data()

    assert data["unsigned_sensor"] == expected


@pytest.mark.asyncio
async def test_scaling_preserves_suggested_precision_above_two(dummy_coordinator, monkeypatch):
    reg = DummyRegister(
        name="fine_sensor",
        address=2817,
        poll_rate=0,
        poll_time=0,
        reg=2,
        multiplier=0.001,
        suggested_precision=3,
    )
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", [reg])

    async def read(address, count=1):
        return [1234]

    dummy_coordinator.modbus.read_holding_registers = read

    data = await dummy_coordinator._async_update_data()

    assert data["fine_sensor"] == 1.234
