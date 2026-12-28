"""Read-only discovery of SC3 input and holding registers."""

from asyncio import sleep
from collections import deque
from typing import Any

from homeassistant.components.modbus.connection import async_get_temporary_unit
from homeassistant.core import HomeAssistant
from modbus_connection import ModbusError, ModbusExceptionError, ModbusTcpParams


def _register_values(values: Any, count: int) -> tuple[list[int] | None, dict]:
    """Accept only complete UInt16 sequences; return errors for single reads."""
    if values is None:
        return None, {"error": "Empty response"}
    if not isinstance(values, (list, tuple)) or len(values) != count:
        return None, {"error": f"Expected {count} register(s) in the response"}
    if any(type(value) is not int or not 0 <= value <= 65535 for value in values):
        return None, {"error": "Response contains values outside UInt16"}
    return list(values), {}


def _format_value(address: int, register_type: str, raw: int) -> dict:
    """Keep raw values alongside possible signed and scaled interpretations."""
    signed = raw if raw < 32768 else raw - 65536
    return {
        "register": address,
        "type": register_type,
        "raw_uint16": raw,
        "int16": signed,
        "factor10": signed / 10,
        "hex": f"0x{raw:04X}",
        "binary": f"{raw:016b}",
    }


async def scan_modbus_range(
    hass: HomeAssistant,
    host: str,
    port: int,
    start_address: int,
    end_address: int,
    register_type: str = "both",
    slave_id: int = 1,
    delay: float = 0.05,
    batch_size: int = 20,
) -> dict[str, Any]:
    """Scan validated inclusive bounds, falling back to individual SC3 reads.

    Uses Home Assistant's shared Modbus connection and never changes the polling
    coordinator. Protocol rejections are local to a register. A transport
    failure aborts the remaining scan and returns the readings already collected.
    """
    register_types = ("input", "holding") if register_type == "both" else (register_type,)
    result = {
        "host": host,
        "port": port,
        "slave_id": slave_id,
        "start_address": start_address,
        "end_address": end_address,
        "register_type": register_type,
        "batch_size": batch_size,
        "delay": delay,
        "results": [],
        "errors": [],
        "aborted": False,
    }
    async with async_get_temporary_unit(hass, ModbusTcpParams(host=host, port=port), unit_id=slave_id) as unit:
        for current_type in register_types:
            read = unit.read_input_registers if current_type == "input" else unit.read_holding_registers
            pending = deque((address, min(batch_size, end_address - address + 1)) for address in range(start_address, end_address + 1, batch_size))
            while pending:
                address, count = pending.popleft()
                try:
                    response = await read(address=address, count=count)
                except ModbusExceptionError as err:
                    if delay:
                        await sleep(delay)
                    if count > 1:
                        # SC3 rejects many reads that do not start at a GLT block's
                        # base address, even when some addresses in a batch exist.
                        pending.extendleft((single, 1) for single in reversed(range(address, address + count)))
                    else:
                        code = getattr(err, "exception_code", None)
                        result["errors"].append(
                            {
                                "register": address,
                                "type": current_type,
                                "count": 1,
                                "error": "Modbus exception response",
                                "exception_code": int(code) if code is not None else None,
                            }
                        )
                    continue
                except (ModbusError, OSError, TimeoutError) as error:
                    result["errors"].append(
                        {
                            "register": address,
                            "type": current_type,
                            "count": count,
                            "error": str(error),
                        }
                    )
                    result["aborted"] = True
                    return result

                if delay:
                    await sleep(delay)

                values, error = _register_values(response, count)
                if values is not None:
                    result["results"].extend(_format_value(address + offset, current_type, raw) for offset, raw in enumerate(values))
                elif count > 1:
                    pending.extendleft((single, 1) for single in reversed(range(address, address + count)))
                else:
                    result["errors"].append(
                        {
                            "register": address,
                            "type": current_type,
                            "count": 1,
                            **error,
                        }
                    )
        return result
