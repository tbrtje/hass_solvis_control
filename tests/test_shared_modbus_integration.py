"""Exercise Home Assistant's shared Modbus connection against a loopback peer."""

import asyncio
import struct
from unittest.mock import MagicMock

from modbus_connection import ModbusTcpParams
import pytest

from custom_components.solvis_leo.coordinator import SolvisModbusCoordinator
from custom_components.solvis_leo.modbus_scan import scan_modbus_range
from custom_components.solvis_leo.registers import DataType, EntityType, ModbusFieldConfig, PollingGroup, RegisterType
from homeassistant.components.modbus import async_get_unit
from homeassistant.components.modbus.connection import async_get_connection_info
from homeassistant.helpers import entity_registry as er
from tests.dummies import DummyEntityRegistry


@pytest.mark.asyncio
async def test_shared_connection_reads_blocks_writes_scans_and_releases(hass, monkeypatch, socket_enabled):
    holding_values = {
        2818: 5,
        **{34048 + offset: offset for offset in range(42)},
    }
    input_values = {
        32768: 0x9B00,
        32769: 0x689B,
        33024: 495,
    }
    requests = []
    connections = []

    async def serve(reader, writer):
        connections.append(writer)
        try:
            while True:
                header = await reader.readexactly(7)
                transaction, protocol, length, unit_id = struct.unpack(">HHHB", header)
                pdu = await reader.readexactly(length - 1)
                function, address, value = struct.unpack(">BHH", pdu)
                requests.append((unit_id, function, address, value))
                if function == 3:
                    words = [holding_values[address + offset] for offset in range(value)]
                    response = struct.pack(">BB", function, len(words) * 2) + b"".join(struct.pack(">H", word) for word in words)
                elif function == 4:
                    words = [input_values[address + offset] for offset in range(value)]
                    response = struct.pack(">BB", function, len(words) * 2) + b"".join(struct.pack(">H", word) for word in words)
                elif function == 6:
                    holding_values[address] = value
                    response = pdu
                else:
                    response = struct.pack(">BB", function | 0x80, 1)
                writer.write(struct.pack(">HHHB", transaction, protocol, len(response) + 1, unit_id) + response)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    entry = MagicMock()
    entry.entry_id = "shared-leo-test"
    entry.data = {
        "host": "127.0.0.1",
        "port": port,
        "poll_rate_high": 10,
        "poll_rate_default": 30,
        "poll_rate_slow": 300,
    }
    test_registers = [
        ModbusFieldConfig(
            name="controller_unix_time",
            address=32768,
            unit=None,
            device_class=None,
            state_class=None,
            multiplier=1,
            count=2,
            datatype=DataType.UINT32,
            register=RegisterType.INPUT,
            poll_rate=PollingGroup.HIGH,
        ),
        ModbusFieldConfig(
            name="warm_water_buffer_temp_s1",
            address=33024,
            unit="°C",
            device_class="temperature",
            state_class=None,
            multiplier=0.1,
            register=RegisterType.INPUT,
            poll_rate=PollingGroup.HIGH,
        ),
        ModbusFieldConfig(
            name="hkr1_schedule",
            address=34048,
            unit=None,
            device_class=None,
            state_class=None,
            multiplier=1,
            count=42,
            register=RegisterType.HOLDING,
            input_type=EntityType.BLOCK,
            poll_rate=PollingGroup.HIGH,
        ),
        ModbusFieldConfig(
            name="hkr1_operating_mode",
            address=2818,
            unit=None,
            device_class=None,
            state_class=None,
            multiplier=1,
            register=RegisterType.HOLDING,
            input_type=EntityType.SELECT,
            poll_rate=PollingGroup.HIGH,
        ),
    ]
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTERS", test_registers)
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.SCHEDULES", ("hkr1_schedule",))
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.DERIVATIVE_SENSORS", {})
    monkeypatch.setattr("custom_components.solvis_leo.coordinator.REGISTER_ADDRESSES_BY_NAME", {r.name: r.address for r in test_registers})
    monkeypatch.setattr(
        er,
        "async_get",
        lambda _hass: DummyEntityRegistry(
            {
                "sensor.hkr1_schedule": MagicMock(
                    unique_id="34048_hkr1_schedule",
                    entity_id="sensor.hkr1_schedule",
                    config_entry_id=entry.entry_id,
                    disabled=False,
                )
            }
        ),
    )

    params = ModbusTcpParams(host="127.0.0.1", port=port)
    release = None
    try:
        unit = async_get_unit(hass, entry, params, unit_id=1)
        release = entry.async_on_unload.call_args.args[0]
        entry.runtime_data = {"modbus": unit}
        coordinator = SolvisModbusCoordinator(hass, entry)

        data = await coordinator._async_update_data()
        assert data["controller_unix_time"] == 1755028224
        assert data["warm_water_buffer_temp_s1"] == 49.5
        assert data["hkr1_schedule"] == tuple(range(42))
        assert data["hkr1_operating_mode"] == 5

        await coordinator.async_write_register("hkr1_operating_mode", 3)
        assert coordinator.data["hkr1_operating_mode"] == 3
        assert holding_values[2818] == 3

        scan = await scan_modbus_range(hass, "127.0.0.1", port, 33024, 33024, register_type="input", delay=0)
        assert [row["raw_uint16"] for row in scan["results"]] == [495]
        assert scan["errors"] == []

        assert len(connections) == 1
        assert async_get_connection_info(hass)[0].units == {"shared-leo-test": [1]}
        assert (1, 4, 32768, 2) in requests
        assert (1, 3, 34048, 42) in requests
        assert (1, 6, 2818, 3) in requests

        await release()
        release = None
        assert async_get_connection_info(hass) == []
    finally:
        if release is not None:
            await release()
        server.close()
        await server.wait_closed()
        for writer in connections:
            writer.close()
            await writer.wait_closed()
