"""Read encrypted tournament payloads from supported releases."""

import hashlib
import json
import zlib

from data.number_utils import format_size


class PayloadTooLargeError(ValueError):
    """A decoded tournament record is larger than the caller allows."""


def decode_saved_json(payload, max_bytes):
    """Decode compressed JSON or the older plain JSON inside encrypted files.

    ``max_bytes`` limits the decompressed size. Without it, a small compressed
    record from a player can expand until the host runs out of memory.
    ``None`` removes the limit after the player confirms a large file.
    """
    if payload.startswith(b'\x1f\x8b'):
        # wbits=31 reads the gzip header that gzip.compress writes.
        decompressor = zlib.decompressobj(wbits=31)
        # A max_length of 0 tells zlib to decompress everything.
        payload = decompressor.decompress(payload, 0 if max_bytes is None else max_bytes)
        if not decompressor.eof:
            if max_bytes is not None and len(payload) >= max_bytes:
                # The full size is unknown without decompressing all of it, which this limit prevents.
                raise PayloadTooLargeError(f"The decompressed data is larger than {format_size(max_bytes)}.")
            raise EOFError("The compressed data ends too early.")
    if max_bytes is not None and len(payload) > max_bytes:
        raise PayloadTooLargeError(f"The data is {format_size(len(payload))}, more than {format_size(max_bytes)}.")
    return json.loads(payload.decode('utf-8'))


def legacy_key_index(key):
    """Return the unsalted SHA-256 key index that older tournament and move files use."""
    return hashlib.sha256(key.encode('utf-8')).hexdigest()
