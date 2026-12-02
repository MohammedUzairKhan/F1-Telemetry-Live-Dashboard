"""Decoder registry: maps a PacketId to the function that decodes that packet type.

To support a new packet type, write a decoder in its own file and decorate it:

    @register_decoder(PacketId.CAR_TELEMETRY)
    def decode_car_telemetry_packet(header, datagram): ...
"""
from typing import Callable, Dict

from .header import PacketHeader, PacketId

# A decoder takes (header, whole datagram) and returns a decoded packet object.
DecoderFunction = Callable[[PacketHeader, bytes], object]

DECODERS: Dict[PacketId, DecoderFunction] = {}


def register_decoder(packet_id: PacketId):
    def attach(decoder_function: DecoderFunction) -> DecoderFunction:
        DECODERS[packet_id] = decoder_function
        return decoder_function
    return attach
