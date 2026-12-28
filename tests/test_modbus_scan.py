"""SC3 range discovery handles rejected blocks without inventing readings."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusError,
    ModbusTcpParams,
    ModbusTimeoutError,
)
import pytest

from custom_components.solvis_leo import modbus_scan


class ScanUnit:
    """Only expose read functions; any write would fail the test."""

    def __init__(self, handler=None, connect_error=None):
        self.handler = handler or (lambda kind, address, count: list(range(address, address + count)))
        self.connect_error = connect_error
        self.calls = []
        self.released = False

    async def _read(self, kind, address, count):
        self.calls.append((kind, address, count))
        answer = self.handler(kind, address, count)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def read_input_registers(self, address, *, count):
        return await self._read("input", address, count)

    async def read_holding_registers(self, address, *, count):
        return await self._read("holding", address, count)


def install_unit(monkeypatch, unit):
    @asynccontextmanager
    async def temporary_unit(hass, params, unit_id):
        if unit.connect_error is not None:
            unit.released = True
            raise unit.connect_error
        try:
            yield unit
        finally:
            unit.released = True

    factory = Mock(side_effect=temporary_unit)
    monkeypatch.setattr(modbus_scan, "async_get_temporary_unit", factory)
    return factory


async def test_range_scan_preserves_unsigned_and_signed_formats(monkeypatch):
    unit = ScanUnit(lambda *args: [0, 32767, 32768, 65535])
    factory = install_unit(monkeypatch, unit)
    hass = object()

    result = await modbus_scan.scan_modbus_range(hass, "sc3", 502, 10, 13, "input", delay=0, batch_size=4)

    factory.assert_called_once_with(hass, ModbusTcpParams(host="sc3", port=502), unit_id=1)
    assert [row["raw_uint16"] for row in result["results"]] == [0, 32767, 32768, 65535]
    assert [row["int16"] for row in result["results"]] == [0, 32767, -32768, -1]
    assert result["results"][-1] == {
        "register": 13,
        "type": "input",
        "raw_uint16": 65535,
        "int16": -1,
        "factor10": -0.1,
        "hex": "0xFFFF",
        "binary": "1111111111111111",
    }
    assert result["errors"] == []
    assert result["aborted"] is False
    assert unit.released


async def test_scan_covers_both_types_and_inclusive_tail_without_overread(monkeypatch):
    unit = ScanUnit()
    factory = install_unit(monkeypatch, unit)

    result = await modbus_scan.scan_modbus_range(None, "sc3", 502, 10, 14, slave_id=7, batch_size=3, delay=0)

    factory.assert_called_once_with(None, ModbusTcpParams(host="sc3", port=502), unit_id=7)
    assert unit.calls == [
        ("input", 10, 3),
        ("input", 13, 2),
        ("holding", 10, 3),
        ("holding", 13, 2),
    ]
    assert [(r["type"], r["register"]) for r in result["results"]] == [(kind, address) for kind in ("input", "holding") for address in range(10, 15)]


async def test_sc3_batch_rejection_falls_back_and_records_only_unreadable_addresses(monkeypatch):
    def answer(kind, address, count):
        if count > 1 or address == 101:
            return IllegalDataAddressError(2)
        return [address]

    unit = ScanUnit(answer)
    install_unit(monkeypatch, unit)
    sleep = AsyncMock()
    monkeypatch.setattr(modbus_scan, "sleep", sleep)

    result = await modbus_scan.scan_modbus_range(None, "sc3", 502, 100, 102, "holding", batch_size=3, delay=0.05)

    assert unit.calls == [
        ("holding", 100, 3),
        ("holding", 100, 1),
        ("holding", 101, 1),
        ("holding", 102, 1),
    ]
    assert [row["register"] for row in result["results"]] == [100, 102]
    assert result["errors"] == [
        {
            "register": 101,
            "type": "holding",
            "count": 1,
            "error": "Modbus exception response",
            "exception_code": 2,
        }
    ]
    assert sleep.await_count == 4
    assert all(call.args == (0.05,) for call in sleep.await_args_list)


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        [1],
        [1, 2, 3],
        [-1, 2],
        [65536, 2],
        [True, 2],
        [1.5, 2],
    ],
)
async def test_malformed_batches_are_never_reported_as_measurements(monkeypatch, response):
    unit = ScanUnit(lambda kind, address, count: response if count > 1 else [address])
    install_unit(monkeypatch, unit)

    result = await modbus_scan.scan_modbus_range(None, "sc3", 502, 20, 21, "input", delay=0, batch_size=2)

    assert [row["raw_uint16"] for row in result["results"]] == [20, 21]
    assert result["errors"] == []


async def test_empty_single_response_is_reported_once(monkeypatch):
    unit = ScanUnit(lambda *args: None)
    install_unit(monkeypatch, unit)

    result = await modbus_scan.scan_modbus_range(None, "sc3", 502, 20, 20, "input", delay=0)

    assert result["results"] == []
    assert result["errors"] == [{"register": 20, "type": "input", "count": 1, "error": "Empty response"}]
    assert len(unit.calls) == 1


@pytest.mark.parametrize(
    "error",
    [ModbusConnectionError("lost"), ModbusTimeoutError("lost"), ModbusError("lost"), TimeoutError("lost"), OSError("lost")],
)
async def test_transport_failure_returns_partial_results_and_stops(monkeypatch, error):
    unit = ScanUnit(lambda kind, address, count: [10] if address == 10 else error)
    install_unit(monkeypatch, unit)

    result = await modbus_scan.scan_modbus_range(None, "sc3", 502, 10, 12, batch_size=1, delay=0)

    assert [row["register"] for row in result["results"]] == [10]
    assert result["errors"][0]["register"] == 11
    assert result["errors"][0]["type"] == "input"
    assert result["aborted"] is True
    assert len(unit.calls) == 2
    assert unit.released


async def test_failed_connection_releases_temporary_unit(monkeypatch):
    unit = ScanUnit(connect_error=ModbusConnectionError("offline"))
    install_unit(monkeypatch, unit)

    with pytest.raises(ModbusConnectionError):
        await modbus_scan.scan_modbus_range(None, "sc3", 502, 10, 10)

    assert unit.calls == []
    assert unit.released


async def test_cancellation_releases_the_scan_connection(monkeypatch):
    unit = ScanUnit()
    install_unit(monkeypatch, unit)
    monkeypatch.setattr(modbus_scan, "sleep", AsyncMock(side_effect=asyncio.CancelledError))

    with pytest.raises(asyncio.CancelledError):
        await modbus_scan.scan_modbus_range(None, "sc3", 502, 10, 20)

    assert unit.released
