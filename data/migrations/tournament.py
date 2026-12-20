"""Read encrypted tournament payloads from supported releases."""

import hashlib
import json
import zlib


class PayloadTooLargeError(ValueError):
    """A decoded tournament record is larger than the caller allows."""


def decode_saved_json(payload, max_bytes):
    """Decode compressed JSON or the older plain JSON inside encrypted files.

    ``max_bytes`` limits the decompressed size. Without it, a small compressed
    record from a player can expand until the host runs out of memory.
    """
    if payload.startswith(b'\x1f\x8b'):
        # wbits=31 reads the gzip header that gzip.compress writes.
        decompressor = zlib.decompressobj(wbits=31)
        payload = decompressor.decompress(payload, max_bytes)
        if not decompressor.eof:
            if len(payload) >= max_bytes:
                raise PayloadTooLargeError(f"The decompressed data is larger than {max_bytes} bytes.")
            raise EOFError("The compressed data ends too early.")
    if len(payload) > max_bytes:
        raise PayloadTooLargeError(f"The data is larger than {max_bytes} bytes.")
    return json.loads(payload.decode('utf-8'))


def legacy_key_index(key):
    """Return the unsalted SHA-256 key index that older tournament and move files use."""
    return hashlib.sha256(key.encode('utf-8')).hexdigest()
