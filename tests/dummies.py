"""
Dummies for Testing

Version: v2.1.0
"""

from modbus_connection import ModbusError

from custom_components.solvis_leo.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PORT,
    POLL_RATE_DEFAULT,
    POLL_RATE_HIGH,
    POLL_RATE_SLOW,
)
from custom_components.solvis_leo.registers import EntityType


class DummyConfigEntry:
    def __init__(self, data=None):
        if data is None:
            self.data = {
                CONF_NAME: "TestDevice",
                CONF_HOST: "127.0.0.1",
                CONF_PORT: 502,
                POLL_RATE_DEFAULT: 30,
                POLL_RATE_SLOW: 300,
                POLL_RATE_HIGH: 10,
            }
        else:
            self.data = data
        self.runtime_data = {}
        self.entry_id = "dummy_entry"
        self.version = 1
        self.minor_version = 0
        self.options = {}


class DummyEntities:
    def __init__(self, entities):
        self._entities = entities

    def __getitem__(self, key):
        return self._entities[key]

    def __iter__(self):
        return iter(self._entities)

    def values(self):
        return self._entities.values()

    def get(self, key):
        return self._entities.get(key)

    def pop(self, key, default=None):
        return self._entities.pop(key, default)


class DummyEntityRegistry:
    def __init__(self, entities=None):
        self.entities = DummyEntities(entities if entities is not None else {})

    async def async_load(self):
        return self

    def async_get_entity_id(self, domain, platform, unique_id):
        return next((entry.entity_id for entry in self.entities.values() if entry.entity_id.startswith(f"{domain}.") and entry.unique_id == unique_id), None)

    def async_get(self, entity_id):
        return self.entities.get(entity_id)

    def async_remove(self, entity_id):
        self.entities.pop(entity_id, None)


class DummyEntity:
    def __init__(self, unique_id, entity_id, config_entry_id="dummy_entry", disabled=False):
        self.unique_id = unique_id
        self.entity_id = entity_id
        self.config_entry_id = config_entry_id
        self.disabled = disabled


class DummyModbusClient:
    def __init__(
        self,
        registers=None,
        host="127.0.0.1",
        port=502,
        raise_on_write=False,
        raise_generic_on_write=False,
    ):
        self.connected = True
        self.registers = registers if registers is not None else [123]
        self.host = host
        self.port = port
        self.raise_on_write = raise_on_write
        self.raise_generic_on_write = raise_generic_on_write

    async def read_input_registers(self, address, count):
        return list(self.registers[:count])

    async def read_holding_registers(self, address, count):
        return list(self.registers[:count])

    async def write_register(self, address, value):
        if self.raise_generic_on_write:
            raise Exception("Generic error")
        if self.raise_on_write:
            raise ModbusError("Test modbus error")


class DummyRegister:
    def __init__(
        self,
        name,
        address,
        poll_rate=10,
        poll_time=10,
        reg=1,  # 1: input, else holding
        multiplier=1.0,
        absolute_value=False,
        byte_swap=False,
        count=1,
        datatype="INT16",
        input_type=0,
        enabled_by_default=True,
        suggested_precision=1,
    ):
        self.name = name
        self.address = address
        self.poll_rate = poll_rate
        self.poll_time = poll_time
        self.register = reg
        self.count = count
        self.datatype = datatype
        self.input_type = EntityType(input_type)
        self.enabled_by_default = enabled_by_default
        self.multiplier = multiplier
        self.absolute_value = absolute_value
        self.byte_swap = byte_swap
        self.suggested_precision = suggested_precision
