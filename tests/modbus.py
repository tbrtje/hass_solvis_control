"""Addressable Modbus test double backed by recorded controller responses."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Self

from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusProtocolError,
    ModbusTimeoutError,
)


class AddressableModbusClient:
    """Return recorded Modbus register lists by function code and base address."""

    def __init__(self, responses: dict[tuple[str, int], dict]) -> None:
        self._responses = responses
        self._illegal_addresses: set[tuple[str, int]] = set()
        self._communication_errors: set[tuple[str, int]] = set()
        self._connection_losses: set[tuple[str, int]] = set()
        self._malformed_responses: set[tuple[str, int]] = set()
        self._timeouts: set[tuple[str, int]] = set()
        self._request_counts: dict[tuple[str, int], int] = {}
        self.connected = True
        self.writes: list[tuple[int, int]] = []

    @classmethod
    def from_inventory(cls, *paths: Path) -> Self:
        responses = {}
        for path in paths:
            document = json.loads(path.read_text(encoding="utf-8"))
            responses.update({(register_type, register["address"]): register[register_type] for register in document["registers"] for register_type in ("holding", "input")})
        return cls(responses)

    async def read_input_registers(self, address: int, count: int) -> list[int] | None:
        return self._read("input", address, count)

    async def read_holding_registers(self, address: int, count: int) -> list[int] | None:
        return self._read("holding", address, count)

    async def write_register(self, address: int, value: int) -> None:
        self.writes.append((address, value))
        self.set_registers("holding", address, [value])

    def fail(self, register_type: str, address: int) -> None:
        """Make one function-code/address pair raise a protocol error."""
        self._communication_errors.add((register_type, address))

    def restore(self, register_type: str, address: int) -> None:
        """Restore the recorded response for one function-code/address pair."""
        key = (register_type, address)
        self._communication_errors.discard(key)
        self._connection_losses.discard(key)
        self._illegal_addresses.discard(key)
        self._malformed_responses.discard(key)
        self._timeouts.discard(key)

    def set_registers(self, register_type: str, address: int, values: list[int]) -> None:
        """Replace a recorded response to simulate changing measurements."""
        self._responses[(register_type, address)] = {"status": "ok", "values": values}

    def lose_connection(self, register_type: str, address: int) -> None:
        """Drop the connection while reading one function-code/address pair."""
        self._connection_losses.add((register_type, address))

    def request_count(self, register_type: str, address: int) -> int:
        """Return how often one function-code/address pair was requested."""
        return self._request_counts.get((register_type, address), 0)

    def reject(self, register_type: str, address: int) -> None:
        """Make one function-code/address pair raise IllegalDataAddressError."""
        self._illegal_addresses.add((register_type, address))

    def malform(self, register_type: str, address: int) -> None:
        """Make one function-code/address pair return None."""
        self._malformed_responses.add((register_type, address))

    def timeout(self, register_type: str, address: int) -> None:
        """Make one function-code/address pair exceed its response timeout."""
        self._timeouts.add((register_type, address))

    def _read(self, register_type: str, address: int, count: int) -> list[int] | None:
        key = (register_type, address)
        self._request_counts[key] = self._request_counts.get(key, 0) + 1
        if key in self._connection_losses:
            self.connected = False
            raise ModbusConnectionError(f"Connection lost at {register_type} register {address}")
        if key in self._communication_errors:
            raise ModbusProtocolError(f"Communication error at {register_type} register {address}")
        if key in self._timeouts:
            raise ModbusTimeoutError(f"Timeout at {register_type} register {address}")
        if key in self._malformed_responses:
            return None
        if key in self._illegal_addresses:
            raise IllegalDataAddressError(2, f"Illegal data address at {register_type} register {address}")
        recorded = self._responses[(register_type, address)]
        if recorded["status"] == "illegal_address":
            raise IllegalDataAddressError(recorded["exception_code"], f"Illegal data address at {register_type} register {address}")
        return list(recorded["values"][:count])
