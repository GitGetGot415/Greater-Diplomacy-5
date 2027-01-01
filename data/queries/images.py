"""Flag and portrait image encoding, decoding, and caching."""

import base64
import binascii
import io
import os
import struct
import tempfile
import zlib
from functools import lru_cache

import pygame

import data.constants as c
from data.io import mod_assets
from data.platform import IS_WEB


#: Every PNG file starts with these bytes. Saved flags and portraits are
#: Base64 PNG text, "DEFAULT", or empty.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


_default_flag_b64 = None


_default_port_b64 = None


_dynamic_image_cache = {}


def clear_image_cache():
    _dynamic_image_cache.clear()


def _load_and_scale_local_image(file_path, size):
    """Helper to safely load and scale a local image file."""
    if os.path.exists(file_path):
        try:
            img = mod_assets.load_image(file_path)
            # Turn processing can copy flag data without a display, including on multiplayer servers.
            if pygame.display.get_surface() is not None:
                img = img.convert_alpha()
            return pygame.transform.scale(img, size)
        except (pygame.error, OSError, ValueError):
            pass
    return None


def get_default_b64(is_portrait=False):
    global _default_flag_b64, _default_port_b64
    cached = _default_port_b64 if is_portrait else _default_flag_b64
    
    if cached is None:
        path = c.DEFAULT_PORTRAIT_PATH if is_portrait else c.DEFAULT_FLAG_PATH
        size = c.PORTRAIT_SIZE if is_portrait else c.FLAG_SIZE
        img = _load_and_scale_local_image(path, size)
        
        cached = encode_surf_to_b64(img) if img else "ERROR"
        
        if is_portrait: _default_port_b64 = cached
        else: _default_flag_b64 = cached
        
    return cached


#: country -> (flag_b64, portrait_b64) for the on-disk assets, or None where
#: there is no file. Answering this needs a disk load, an alpha conversion, a
#: rescale and a full-buffer base64 per country, and the answer cannot change
#: while the game runs -- but scrub_default_images is called once per country per
#: history snapshot, so on a 130-turn 752-country save it was being computed
#: ~98,000 times and cost 8.9 seconds of every save.
_local_image_b64_cache = {}


def _local_image_b64(country):
    """Base64 of this country's own flag/portrait files, memoised for the process."""
    cached = _local_image_b64_cache.get(country)
    if cached is None:
        f_img = _load_and_scale_local_image(os.path.join(c.FLAGS_DIR, f"{country}.png"), c.FLAG_SIZE)
        p_img = _load_and_scale_local_image(os.path.join(c.PORTRAITS_DIR, f"{country}.png"), c.PORTRAIT_SIZE)
        cached = (encode_surf_to_b64(f_img) if f_img else None,
                  encode_surf_to_b64(p_img) if p_img else None)
        _local_image_b64_cache[country] = cached
    return cached


def scrub_default_images(nation_data_block):
    """Replace Base64 images with 'DEFAULT' when that value loads the same image."""
    def_flag = get_default_b64(is_portrait=False)
    def_port = get_default_b64(is_portrait=True)

    for country, data in nation_data_block.items():
        flag_b64, port_b64 = _local_image_b64(country)

        # The loader tries the country's file first and uses the global image
        # only when that file is unavailable.
        stored_flag = data.get("flag_data")
        if stored_flag and stored_flag == (flag_b64 or def_flag):
            data["flag_data"] = "DEFAULT"

        stored_port = data.get("portrait_data")
        if stored_port and stored_port == (port_b64 or def_port):
            data["portrait_data"] = "DEFAULT"


def _png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def encode_rgba_to_b64(pixels, size):
    """Encode RGBA pixel bytes as Base64 PNG text.

    The same pixels always give the same text, so saved images can be compared
    with the encoded default and local images.
    """
    width, height = size
    stride = width * 4
    # Each PNG row starts with its filter type. Type 0 stores the row unchanged.
    rows = b"".join(b"\x00" + pixels[start:start + stride] for start in range(0, stride * height, stride))
    png = (PNG_SIGNATURE
           + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + _png_chunk(b"IDAT", zlib.compress(rows, 9))
           + _png_chunk(b"IEND", b""))
    return base64.b64encode(png).decode("ascii")


def encode_surf_to_b64(surf):
    """Encode a pygame surface as Base64 PNG text."""
    return encode_rgba_to_b64(pygame.image.tobytes(surf, "RGBA"), surf.get_size())


def load_png_b64(text, *, expected_size=None):
    """Return the surface of Base64 PNG text at its own size.

    Raises ValueError for text that is not Base64 PNG, and pygame.error for a PNG pygame cannot read.
    """
    png = base64.b64decode(text, validate=True)
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError("Saved image text is not a PNG image.")
    if expected_size is not None and (len(png) < 33 or png[8:16] != b"\x00\x00\x00\x0dIHDR"
                                      or struct.unpack_from(">II", png, 16) != expected_size):
        raise ValueError("Saved image has the wrong dimensions.")
    if IS_WEB:
        # The Emscripten/WASM wheel rejects BytesIO streams with RuntimeError, while file paths in MEMFS load cleanly.
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as target:
            target.write(png)
            temp_path = target.name
        try:
            return pygame.image.load(temp_path)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
    return pygame.image.load(io.BytesIO(png), "image.png")


def is_sized_png_b64(text, size):
    # Allow overhead above the shared encoder's RGBA output, with a bound before decoding or caching.
    return (isinstance(text, str) and 0 < len(text) <= 128 + 8 * size[0] * size[1]
            and _is_sized_png_b64(text, size))


@lru_cache(maxsize=256)
def _is_sized_png_b64(text, size):
    try:
        return load_png_b64(text, expected_size=size).get_size() == size
    except (ValueError, pygame.error):
        return False


def decode_b64_to_surf(b64_str, size, is_portrait=False, country_name=None):
    """Decode Base64 PNG text, or the country's file or default image for "DEFAULT"."""
    cache_key = (b64_str, size, is_portrait, country_name)
    if cache_key in _dynamic_image_cache:
        return _dynamic_image_cache[cache_key]

    scaled = None
    if not b64_str or b64_str == "DEFAULT":
        # --- Check for country-specific local file first ---
        if country_name:
            base_dir = c.PORTRAITS_DIR if is_portrait else c.FLAGS_DIR
            scaled = _load_and_scale_local_image(os.path.join(base_dir, f"{country_name}.png"), size)
            
        # --- Fallback to absolute default ---
        if not scaled:
            path = c.DEFAULT_PORTRAIT_PATH if is_portrait else c.DEFAULT_FLAG_PATH
            scaled = _load_and_scale_local_image(path, size)
            
        if not scaled: # Failsafe
            scaled = pygame.Surface(size, pygame.SRCALPHA)
            scaled.fill((200, 200, 200, 255))
    else:
        try:
            scaled = load_png_b64(b64_str)
            if scaled.get_size() != tuple(size):
                scaled = pygame.transform.scale(scaled, size)
        except (TypeError, ValueError, binascii.Error, pygame.error):
            scaled = pygame.Surface(size, pygame.SRCALPHA)
            scaled.fill((255, 255, 255, 255))

    _dynamic_image_cache[cache_key] = scaled
    return scaled
