"""Write H.264 pictures into an MP4 file.

Browsers encode the pictures but do not write video files. Desktop versions use
FFmpeg, which writes its own file. See data/io/video_export.py.
"""

import struct

TIMESCALE = 90_000
_UNITY_MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def _box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I", 8 + len(body)) + kind + body


def _full_box(kind, *parts, version=0, flags=0):
    return _box(kind, struct.pack(">I", version << 24 | flags), *parts)


def _table(kind, row_format, rows, **options):
    return _full_box(kind, struct.pack(">I", len(rows)), *(struct.pack(row_format, *row) for row in rows), **options)


def _sample_entry(size, decoder_config):
    # Six reserved bytes, the data reference, 16 unused bytes, the picture size, and 72 pixels per inch.
    picture = struct.pack(">6xH16xHHIIIH32xHh", 1, *size, 0x480000, 0x480000, 0, 1, 24, -1)
    return _full_box(b"stsd", struct.pack(">I", 1), _box(b"avc1", picture, _box(b"avcC", decoder_config)))


def _movie(size, sample_time, samples, decoder_config, data_offset):
    duration = sample_time * len(samples)
    key_samples = [(number,) for number, sample in enumerate(samples, 1) if sample["key"]]
    # An encoder can store a picture before an earlier one that depends on it.
    shifts = [(1, sample["index"] - number) for number, sample in enumerate(samples)]
    sample_tables = [
        _sample_entry(size, decoder_config),
        _table(b"stts", ">II", [(len(samples), sample_time)]),
        _table(b"stss", ">I", key_samples),
        _table(b"stsc", ">III", [(1, len(samples), 1)]),
        _full_box(b"stsz", struct.pack(">II", 0, len(samples)),
                  *(struct.pack(">I", sample["size"]) for sample in samples)),
        _table(b"stco", ">I", [(data_offset,)]),
    ]
    if any(shift for _count, shift in shifts):
        sample_tables.append(_table(b"ctts", ">Ii", [(count, shift * sample_time) for count, shift in shifts], version=1))
    media_information = _box(
        b"minf", _full_box(b"vmhd", bytes(8), flags=1),
        _box(b"dinf", _full_box(b"dref", struct.pack(">I", 1), _full_box(b"url ", flags=1))),
        _box(b"stbl", *sample_tables))
    track = _box(
        b"trak",
        _full_box(b"tkhd", struct.pack(">IIIII16x", 0, 0, 1, 0, duration), _UNITY_MATRIX,
                  struct.pack(">II", size[0] << 16, size[1] << 16), flags=3),
        _box(b"mdia",
             # 0x55C4 is the language code for an unspecified language.
             _full_box(b"mdhd", struct.pack(">IIIIHH", 0, 0, TIMESCALE, duration, 0x55C4, 0)),
             _full_box(b"hdlr", struct.pack(">I4s12x", 0, b"vide"), b"\0"),
             media_information))
    header = _full_box(b"mvhd", struct.pack(">IIIIIH10x", 0, 0, TIMESCALE, duration, 0x10000, 0x100),
                       _UNITY_MATRIX, bytes(24), struct.pack(">I", 2))
    return _box(b"moov", header, track)


def write_mp4(path, size, speed, samples, decoder_config, data):
    """Write a video that shows speed pictures each second.

    samples lists the encoded pictures in stored order, each with its byte size,
    its key flag, and its index in the shown order. data holds their bytes.
    decoder_config is the AVCDecoderConfigurationRecord from the encoder.
    """
    file_type = _box(b"ftyp", b"isom", struct.pack(">I", 0x200), b"isomiso2avc1mp41")
    sample_time = TIMESCALE // speed

    def movie(data_offset):
        return _movie(size, sample_time, samples, decoder_config, data_offset)

    # The offset has a fixed width, so the first pass gives the final length.
    movie_box = movie(len(file_type) + len(movie(0)) + 8)
    with open(path, "wb") as file:
        file.write(file_type + movie_box + _box(b"mdat", data))
